"""Clip library: grid/list view, context menus, scanning, filtering and metadata.

Mixed into the main application. These methods populate and refresh the clip
library, drive the right-click menus and clip deletion, handle sorting/filtering,
resolve game names and icons, and let the user choose the clips folder. They run on
the application instance and reach its widgets and state through self.
"""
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


_CLIP_HEALTH_ROLE = Qt.UserRole + 2
_CLIP_HEALTH_ISSUES_ROLE = Qt.UserRole + 3
_CLIP_CURED_ROLE = Qt.UserRole + 4
_CLIP_DURATION_PLACEHOLDERS = ("", "--:--", "—", "--")


def _format_library_duration_sec(seconds: float | None) -> str:
    """Format a duration in seconds identically to ``_parse_duration_from_mpd``."""
    if seconds is None:
        return ""
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(val) or val <= 0.0:
        return ""
    total_s = int(val)
    if total_s <= 0:
        total_s = 1
    h, rem = divmod(total_s, 3600)
    m, s = divmod(rem, 60)
    if h == 0 and m == 0:
        return f"{s}s"
    if h == 0:
        return f"{m}m {s}s"
    return f"{h}h {m}m {s}s"
_CLIP_CARD_FADE_OUT_MS = 200
_CLIP_CARD_FADE_IN_MS = 220
_CLIP_CARD_CASCADE_STEP_MS = 16
_CLIP_CARD_CASCADE_MAX_MS = 140
_CLIP_CARD_CASCADE_WINDOW_S = 0.25
_CLIP_SCROLL_IDLE_MS = 120
# Creating real cards still needs the GUI thread. Keep each batch short.
_CLIP_VIEWPORT_BUDGET_S = .009
_CLIP_VIEWPORT_GAP_MS = 8
_CLIP_VIEWPORT_SCROLL_MS = 12
_CLIP_SELECTION_PRIORITY_S = .04
_CLIP_EAGER_CARD_BUDGET_S = .012
_CLIP_EAGER_CARD_GAP_MS = 4
# Spread visited-card work over the gaps between scroll and paint events.
_CLIP_IDLE_FILL_GAP_MS = 16
_CLIP_IDLE_FILL_INPUT_GRACE_S = .012


class _ClipsViewportFilter(QObject):
    """Refill the clips shelf on resize and remember the views Qt paints.

    Progressive discover finishes while the shell is still hidden. That pass
    sees a short viewport (about three big rows) and used to treat it as the
    whole screen. Show/resize is the first moment the 2K pane is real.
    """

    def __init__(self, host, parent=None):
        super().__init__(parent)
        self._host = host
        self._last_size = None
        self.wheel_input = QTimer(self)
        self.wheel_input.setSingleShot(True)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.Wheel:
            # Wheel scrolling is handled synchronously by the view or bar.
            self.wheel_input.start(0)
        elif kind == QEvent.Type.KeyPress and event.key() in (
            Qt.Key.Key_Up, Qt.Key.Key_Down, Qt.Key.Key_Left, Qt.Key.Key_Right,
        ):
            self.wheel_input.start(0)
        elif kind == QEvent.Type.MouseButtonPress:
            self.wheel_input.stop()
        if obj is not self.parent():
            if kind == QEvent.Type.Paint:
                self._host._remember_painted_clips()
            return False
        if kind == QEvent.Type.Show:
            note = getattr(self._host, "_clips_note_pane_shown", None)
            if callable(note):
                note()
            return False
        if kind != QEvent.Type.Resize:
            return False
        size = event.size()
        if size == self._last_size:
            return False
        self._last_size = QSize(size)
        # Ignore the pre-layout 0×0 pass; the real size arrives with the next resize.
        if size.width() < 2 or size.height() < 2:
            return False
        refresh = getattr(self._host, "_schedule_clips_viewport_refresh", None)
        if callable(refresh):
            # Same turn as the resize. A 50ms delay was another gap between
            # the short shelf and the cards that fit the new height.
            refresh(0)
        return False


def _clips_card_cell_size(app) -> QSize:
    from steempeg.ui.library.card_sizes import card_cell_size

    return card_cell_size(getattr(app, "_clips_card_size", None))


def _library_root_is_covered(path: str, roots) -> bool:
    """True when ``path`` is already one of ``roots``, sits inside one, or contains one."""
    key = os.path.normcase(os.path.normpath(path))
    for root in roots or []:
        if not root:
            continue
        other = os.path.normcase(os.path.normpath(root))
        if key == other:
            return True
        if key.startswith(other.rstrip(os.sep) + os.sep):
            return True
        if other.startswith(key.rstrip(os.sep) + os.sep):
            return True
    return False


def _merge_discovered_roots(*groups) -> list:
    """Joins discovered Steam folder lists in order, dropping paths already covered by an earlier one."""
    merged: list = []
    for group in groups:
        for path in group or []:
            if not _library_root_is_covered(path, merged):
                merged.append(os.path.normpath(path))
    return merged


class LibraryMixin:
    def _sync_library_scrollbars(self, *, force_hide: bool = False) -> None:
        from steempeg.ui.library.library_styles import sync_library_scrollbars

        sync_library_scrollbars(self, force_hide=force_hide)

    # --- Clip health cache (mtime-keyed, persisted between sessions) ---
    def _clip_health_cache_path(self):
        return os.path.join(self.cache_dir, "clip_health_cache.json")

    def _ensure_clip_health_cache(self):
        if not hasattr(self, "_clip_health_cache"):
            self._clip_health_cache = json_cache.read_json(self._clip_health_cache_path(), default={})

    def _save_clip_health_cache(self):
        self._ensure_clip_health_cache()
        json_cache.write_json(self._clip_health_cache_path(), self._clip_health_cache)

    # --- Rendered export health cache (mtime+size keyed) ---
    def _rendered_health_cache_path(self):
        return os.path.join(self.cache_dir, "rendered_health_cache.json")

    def _ensure_rendered_health_cache(self):
        if not hasattr(self, "_rendered_health_cache"):
            self._rendered_health_cache = json_cache.read_json(
                self._rendered_health_cache_path(), default={}
            )

    def _save_rendered_health_cache(self):
        self._ensure_rendered_health_cache()
        json_cache.write_json(self._rendered_health_cache_path(), self._rendered_health_cache)

    def _store_rendered_health_cache(self, file_path: str, assessment) -> None:
        """Persist assess result keyed by path + mtime + size."""
        from steempeg.core.rendered_health import (
            RENDERED_HEALTH_RULES_VERSION,
            RenderedHealthAssessment,
        )

        if not file_path or not isinstance(assessment, RenderedHealthAssessment):
            return
        self._ensure_rendered_health_cache()
        norm = os.path.normpath(file_path)
        try:
            st = os.stat(file_path)
            mtime = st.st_mtime
            size = st.st_size
        except OSError:
            mtime, size = 0.0, 0
        self._rendered_health_cache[norm] = {
            "mtime": mtime,
            "size": size,
            "rules_version": RENDERED_HEALTH_RULES_VERSION,
            "level": assessment.report.level.value,
            "issues": list(assessment.report.issues),
            "duration_sec": assessment.duration_sec,
            "duration_stream_sec": assessment.duration_stream_sec,
            "duration_format_sec": assessment.duration_format_sec,
        }
        self._save_rendered_health_cache()

    def _seed_rendered_health_cache_row(self, row) -> None:
        """Seed cache from companion fields collected during rendered scan (no ffprobe)."""
        from steempeg.core.rendered_health import RenderedHealthAssessment

        level_raw = getattr(row, "health_level", "") or ""
        if not level_raw:
            return
        try:
            level = health.ClipHealth(level_raw)
        except ValueError:
            return
        if level == health.ClipHealth.CURED:
            level = (
                health.ClipHealth.DEGRADED
                if getattr(row, "health_issues", None)
                else health.ClipHealth.HEALTHY
            )
        assessment = RenderedHealthAssessment(
            health.ClipHealthReport(level, list(getattr(row, "health_issues", None) or [])),
            duration_stream_sec=getattr(row, "duration_stream_sec", None),
            duration_format_sec=getattr(row, "duration_format_sec", None),
            duration_sec=getattr(row, "duration_sec", None),
        )
        self._ensure_rendered_health_cache()
        norm = os.path.normpath(row.full_path)
        self._rendered_health_cache[norm] = {
            "mtime": float(getattr(row, "file_mtime", 0.0) or 0.0),
            "size": int(getattr(row, "file_size", 0) or 0),
            "level": assessment.report.level.value,
            "issues": list(assessment.report.issues),
            "duration_sec": assessment.duration_sec,
            "duration_stream_sec": assessment.duration_stream_sec,
            "duration_format_sec": assessment.duration_format_sec,
        }
        dirty = getattr(self, "_rendered_health_cache_dirty", 0) + 1
        self._rendered_health_cache_dirty = dirty
        if dirty >= 25:
            self._save_rendered_health_cache()
            self._rendered_health_cache_dirty = 0

    def _resolve_rendered_health(
        self, file_path: str, *, force: bool = False
    ):
        """Return RenderedHealthAssessment, using disk cache when mtime/size match."""
        from steempeg.core.rendered_health import (
            RENDERED_HEALTH_RULES_VERSION,
            RenderedHealthAssessment,
            assess_rendered_health,
        )
        from steempeg.core.rendered_media import (
            is_sane_media_duration,
            load_rendered_companion_meta,
        )

        if not file_path or not os.path.isfile(file_path):
            return RenderedHealthAssessment(
                health.ClipHealthReport(health.ClipHealth.DEAD, ["File missing or unreadable"]),
            )

        self._ensure_rendered_health_cache()
        norm = os.path.normpath(file_path)
        try:
            st = os.stat(file_path)
            mtime = st.st_mtime
            size = st.st_size
        except OSError:
            mtime, size = 0.0, 0

        if not force:
            entry = self._rendered_health_cache.get(norm)
            if (
                entry
                and entry.get("mtime") == mtime
                and entry.get("size") == size
                and entry.get("rules_version") == RENDERED_HEALTH_RULES_VERSION
            ):
                try:
                    level = health.ClipHealth(entry["level"])
                except ValueError:
                    level = health.ClipHealth.DEAD
                return RenderedHealthAssessment(
                    health.ClipHealthReport(level, list(entry.get("issues") or [])),
                    duration_stream_sec=entry.get("duration_stream_sec"),
                    duration_format_sec=entry.get("duration_format_sec"),
                    duration_sec=entry.get("duration_sec"),
                )

            meta = load_rendered_companion_meta(
                file_path, cache_dir=getattr(self, "cache_dir", None)
            ) or {}
            if (
                meta.get("mtime_ns") == getattr(st, "st_mtime_ns", None)
                and meta.get("size") == size
                and meta.get("health")
                and meta.get("health_rules_version") == RENDERED_HEALTH_RULES_VERSION
            ):
                issues = list(meta.get("health_issues") or [])
                try:
                    level = health.ClipHealth(str(meta.get("health")))
                    if level == health.ClipHealth.CURED:
                        level = (
                            health.ClipHealth.DEGRADED
                            if issues
                            else health.ClipHealth.HEALTHY
                        )
                except ValueError:
                    level = health.ClipHealth.HEALTHY
                assessment = RenderedHealthAssessment(
                    health.ClipHealthReport(level, issues),
                    duration_stream_sec=meta.get("duration_stream_sec"),
                    duration_format_sec=meta.get("duration_format_sec"),
                    duration_sec=meta.get("duration_sec"),
                )
                self._store_rendered_health_cache(file_path, assessment)
                return assessment

        expected = None
        meta = load_rendered_companion_meta(
            file_path, cache_dir=getattr(self, "cache_dir", None)
        ) or {}
        raw = meta.get("expected_duration_sec")
        if is_sane_media_duration(raw):
            expected = float(raw)
        assessment = assess_rendered_health(
            file_path,
            expected_duration_sec=expected,
            cache_dir=getattr(self, "cache_dir", None),
        )
        self._store_rendered_health_cache(file_path, assessment)
        return assessment

    def get_rendered_health_report(self, file_path: str):
        return self._resolve_rendered_health(file_path).report

    def get_rendered_display_health_report(self, file_path: str):
        from steempeg.core.rendered_health import display_report_from_companion
        from steempeg.core.rendered_media import load_rendered_companion_meta

        assessment = self._resolve_rendered_health(file_path)
        meta = load_rendered_companion_meta(
            file_path, cache_dir=getattr(self, "cache_dir", None)
        )
        return display_report_from_companion(meta, assessment.report)

    def _active_rendered_preview_path(self) -> str | None:
        """Flat export currently in the player (mp4/mkv/…), if any.

        Prefer this over DASH folder health — panel mode alone is not enough
        (tab switch / queue open can leave an export playing under Clips chrome).
        """
        from steempeg.ui.library.rendered_library import RENDERED_ALL_EXTS

        for candidate in (
            getattr(self, "_rendered_media_path", None),
            getattr(self, "_preview_clip_path", None),
        ):
            if not candidate or not os.path.isfile(candidate):
                continue
            ext = os.path.splitext(candidate)[1].lower()
            if ext in RENDERED_ALL_EXTS:
                return candidate
        return None

    def _resolve_clip_health(
        self, full_path: str, *, fast: bool, force: bool = False
    ) -> health.ClipHealthReport:
        """Return clip health, using disk cache on fast rescans."""
        self._ensure_clip_health_cache()
        norm = os.path.normpath(full_path)
        try:
            mtime = os.path.getmtime(full_path)
        except OSError:
            mtime = 0.0

        if not force:
            entry = self._clip_health_cache.get(norm)
            if entry and entry.get("mtime") == mtime:
                try:
                    level = health.ClipHealth(entry["level"])
                except ValueError:
                    level = health.ClipHealth.DEAD
                return health.ClipHealthReport(level, list(entry.get("issues") or []))

        report = health.assess_clip_health(full_path, probe=not fast)
        if report.probe_failed:
            self._clip_health_cache.pop(norm, None)
            return report
        self._clip_health_cache[norm] = {
            "mtime": mtime,
            "level": report.level.value,
            "issues": report.issues,
        }
        self._save_clip_health_cache()
        return report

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

    _REFRESH_PULSE_MIN_MS = 320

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
        LibraryMixin.refresh_library(self)

    def full_refresh_all_libraries(self) -> None:
        """Rescan every library panel from scratch (Clips + Rendered + Screenshots)."""
        self._begin_refresh_visual_feedback(light=False)
        if hasattr(self, "set_status"):
            self.set_status("Refreshing all libraries…")
        # Clips — always (even if another tab is active).
        LibraryMixin.refresh_library(self)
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

        worker = SteamNamesRefreshWorker(ids, self.ui)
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
        """Force-reprobe duration health for every file in the Rendered videos list."""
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

        if hasattr(self, "set_status"):
            self.set_status(f"Re-checking rendered health (0/{len(paths)})…")

        healthy = degraded = dead = cured = 0
        for i, path in enumerate(paths, start=1):
            assessment = self._resolve_rendered_health(path, force=True)
            level = assessment.report.level
            if level == health.ClipHealth.HEALTHY:
                healthy += 1
            elif level == health.ClipHealth.DEGRADED:
                degraded += 1
            elif level == health.ClipHealth.CURED:
                cured += 1
            else:
                dead += 1
            if hasattr(self, "set_status") and (i == len(paths) or i % 5 == 0):
                self.set_status(f"Re-checking rendered health ({i}/{len(paths)})…")
                QApplication.processEvents()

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
            f"Checked {len(paths)} file(s).\n\n"
            f"Healthy: {healthy}\n"
            f"Issues: {degraded}\n"
            f"Cured: {cured}\n"
            f"Dead: {dead}\n\n"
            "This checks duration metadata only — not mid-file A/V corruption.",
        )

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

    def _on_refresh_worker_failed(self, message: str) -> None:
        quiet = bool(getattr(self, "_steam_refresh_quiet", False))
        chain = bool(getattr(self, "_steam_refresh_chain_names", False))
        self._steam_refresh_quiet = False
        self._steam_refresh_chain_names = False
        self._health_recheck_worker = None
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
    def _stop_library_scan(self):
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        worker = getattr(self, "_library_scan_worker", None)
        if worker is not None:
            if worker.isRunning():
                worker.requestInterruption()
                worker.wait(5000)
            self._library_scan_worker = None
        self._maybe_finish_refresh_visual_feedback()

    def _stop_clip_poster_backfill(self):
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is not None:
            posters.reset()
        self._clip_poster_pending = []
        worker = getattr(self, "_clip_poster_worker", None)
        self._clip_poster_worker = None
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(3000)

    def _clips_filtered_table_paths(self) -> list[str]:
        """Clip paths that pass the current filter (non-hidden table rows).

        Background poster/duration work must stay inside this set — filtered-out
        clips are placeholders only and must not steal ffmpeg / MPD time.
        """
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return []
        paths: list[str] = []
        seen: set[str] = set()
        for row in range(table.rowCount()):
            if table.isRowHidden(row):
                continue
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if not path:
                continue
            key = os.path.normcase(os.path.normpath(str(path)))
            if key in seen:
                continue
            seen.add(key)
            paths.append(str(path))
        return paths

    def _prioritize_live_clip_paths(self, paths: list[str]) -> list[str]:
        """Viewport-live cards first, then the rest of the filtered set."""
        live = getattr(self, "_clip_live_paths", None)
        if not isinstance(live, set) or not live:
            return list(paths)
        head: list[str] = []
        tail: list[str] = []
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in live:
                head.append(path)
            else:
                tail.append(path)
        return head + tail

    def _schedule_clip_poster_backfill(self, *, include_hidden: bool = False):
        """Resolve missing card previews on the existing background poster worker."""
        if getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None or not hasattr(self, "cache_dir"):
            return

        missing: list[str] = []
        for row in range(grid.count()):
            item = grid.item(row)
            if item.isHidden() and not include_hidden:
                continue
            card = grid.itemWidget(item)
            path = item.data(Qt.UserRole + 1)
            if path and isinstance(card, ClipCard) and not card.has_thumbnail():
                missing.append(str(path))
        self._enqueue_clip_poster_paths(missing)

    def _enqueue_clip_poster_paths(self, paths: list[str]) -> None:
        """Append paths for the eager and snapshot modes to the poster queue."""
        if not paths or not hasattr(self, "cache_dir"):
            return
        pending = getattr(self, "_clip_poster_pending", None)
        if not isinstance(pending, list):
            pending = []
            self._clip_poster_pending = pending
        seen = {os.path.normcase(os.path.normpath(p)) for p in pending}
        for path in paths:
            key = os.path.normcase(os.path.normpath(path))
            if key in seen:
                continue
            seen.add(key)
            pending.append(path)
        self._pump_clip_poster_queue()

    def _pump_clip_poster_queue(self) -> None:
        """Run a tiny poster batch so marquee ticks are not starved."""
        pending = getattr(self, "_clip_poster_pending", None)
        if not isinstance(pending, list) or not pending:
            return
        if not hasattr(self, "cache_dir") or getattr(self, "_clip_poster_worker", None) is not None:
            return
        batch = pending[:5]
        del pending[:5]
        self._clip_poster_worker = ClipPosterBackfillWorker(
            batch, self.cache_dir, self.ui
        )
        self._clip_poster_worker.poster_ready.connect(self._on_clip_poster_ready)
        self._clip_poster_worker.finished.connect(self._on_clip_poster_batch_done)
        self._clip_poster_worker.finished.connect(self._clip_poster_worker.deleteLater)
        self._clip_poster_worker.start()

    def _on_clip_poster_ready(self, clip_path: str, thumb_path: str):
        if self.sender() is not getattr(self, "_clip_poster_worker", None):
            return
        self._apply_clip_poster_thumb(clip_path, thumb_path)

    def _clips_posters(self) -> ProgressivePosters:
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is None:
            posters = self._progressive_clip_posters = ProgressivePosters(self.cache_dir, self.ui)
            posters.ready.connect(self._apply_clip_poster_thumb)
        return posters

    def _apply_clip_poster_thumb(self, clip_path: str, thumbnail: str | QImage) -> None:
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        key = self._clip_key(clip_path)
        if isinstance(thumbnail, QImage):
            # A prepared image can arrive before its widget exists. The cache
            # supplies it later, when the widget is built on the GUI thread.
            index = self._clips_poster_indexes.get(key)
            if index is not None and index.isValid():
                self._paint_clip_poster(grid.item(index.row()), thumbnail)
            return

        for i in range(grid.count()):
            item = grid.item(i)
            if self._grid_item_clip_key(item) == key:
                self._paint_clip_poster(item, thumbnail)
                break

    def _paint_clip_poster(self, item, thumbnail: str | QImage) -> None:
        grid = self.grid_clips
        card = grid.itemWidget(item)
        if card is None:
            return
        animate = (
            getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_clips_scan_active", False)
            and not card.has_thumbnail()
            and card.isVisible()
            and grid.viewport().rect().intersects(grid.visualItemRect(item))
        )
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        delay = 0 if (not animate or scrolling) else self._clip_card_cascade_delay_ms()
        if isinstance(thumbnail, QImage):
            card.set_thumbnail_image(thumbnail, animate=animate, delay_ms=delay)
        else:
            card.set_thumbnail(thumbnail, animate=animate, delay_ms=delay)
        if animate:
            self._clips_revealing_thumbnails.add(card)
        row = self._table_row_for_grid_item(item)
        title = self.ui.table_clips.item(row, 0) if row >= 0 else None
        dead = title is not None and self._row_display_health_level(title) == health.ClipHealth.DEAD.value
        card.set_unavailable(dead=dead, no_preview=not card.has_thumbnail())

    def _on_clip_poster_batch_done(self):
        if self.sender() is not getattr(self, "_clip_poster_worker", None):
            return
        self._clip_poster_worker = None
        pending = getattr(self, "_clip_poster_pending", None)
        if isinstance(pending, list) and pending:
            QTimer.singleShot(100, self._pump_clip_poster_queue)

    @staticmethod
    def _folder_has_dash_recording(folder_path: str, max_depth: int = 4) -> bool:
        """True when a folder itself (within a few levels) contains DASH manifests/chunks."""
        if not folder_path or not os.path.isdir(folder_path):
            return False
        base_depth = os.path.normpath(folder_path).count(os.sep)
        for root, dirs, files in os.walk(folder_path):
            depth = root.count(os.sep) - base_depth
            if depth > max_depth:
                dirs.clear()
                continue
            if any(name.endswith(".mpd") for name in files):
                return True
            if any("chunk-stream" in name for name in files):
                return True
        return False

    @staticmethod
    def _is_steam_clip_container_folder(folder_path: str) -> bool:
        """Steam wrapper ``<appid>_<date>_<time>/clips/fg_…`` — not a clip itself."""
        if not folder_path or not os.path.isdir(folder_path):
            return False
        base = os.path.basename(folder_path).lower()
        if base.startswith(("clip_", "bg_", "fg_")):
            return False
        parts = base.split("_")
        if not (len(parts) == 3 and parts[0].isdigit() and len(parts[1]) == 8 and parts[2].isdigit()):
            return False
        for sub in ("clips", "video"):
            sub_path = os.path.join(folder_path, sub)
            if not os.path.isdir(sub_path):
                continue
            try:
                for item in os.listdir(sub_path):
                    if item.lower().startswith(("clip_", "bg_", "fg_")):
                        return True
            except OSError:
                pass
        return False

    @staticmethod
    def _is_clip_library_root(folder_path: str) -> bool:
        """Folder that groups recordings (``CLIPS``, ``clips``, …) — not a clip itself."""
        if not folder_path or not os.path.isdir(folder_path):
            return False
        base = os.path.basename(folder_path).lower()
        if base in ("clips", "video", "gamerecordings"):
            return True
        try:
            entries = [
                name
                for name in os.listdir(folder_path)
                if os.path.isdir(os.path.join(folder_path, name))
            ]
        except OSError:
            return False
        if not entries:
            return False
        steam_like = [n for n in entries if n.lower().startswith(("clip_", "bg_", "fg_"))]
        return len(steam_like) == len(entries)

    def _looks_like_single_clip_folder(self, folder_path: str) -> bool:
        if self._is_steam_clip_container_folder(folder_path):
            return False
        if self._is_clip_library_root(folder_path):
            return False
        name = os.path.basename(folder_path).lower()
        if name.startswith(("clip_", "bg_", "fg_")):
            return True
        return self._folder_has_dash_recording(folder_path)

    def _context_menu_clip_paths_table(self, pos) -> list:
        item = self.ui.table_clips.itemAt(pos)
        if not item:
            return []

        clicked_row = item.row()
        selected_rows = {idx.row() for idx in self.ui.table_clips.selectionModel().selectedRows()}
        if clicked_row in selected_rows and len(selected_rows) > 1:
            rows = sorted(selected_rows)
        else:
            rows = [clicked_row]

        paths = []
        seen = set()
        for row in rows:
            cell = self.ui.table_clips.item(row, 0)
            if not cell:
                continue
            path = cell.data(Qt.UserRole)
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.exists(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def _context_menu_clip_paths_grid(self, pos) -> list:
        item = self.grid_clips.itemAt(pos)
        return self._context_menu_clip_paths_from_grid_item(item)

    def _context_menu_clip_paths_from_grid_item(self, item) -> list:
        """Resolve delete/open targets from a known grid item (no itemAt re-hit)."""
        if not item:
            return []

        clicked_path = item.data(Qt.UserRole + 1)
        selected_items = self.grid_clips.selectedItems()
        selected_paths = [
            it.data(Qt.UserRole + 1) for it in selected_items if it.data(Qt.UserRole + 1)
        ]

        if clicked_path in selected_paths and len(selected_paths) > 1:
            candidates = selected_paths
        else:
            candidates = [clicked_path]

        paths = []
        seen = set()
        for path in candidates:
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen or not os.path.exists(path):
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def get_clip_health_report(self, clip_path) -> health.ClipHealthReport:
        """Return cached scan-time health for a clip path, or assess on demand."""
        if not clip_path or not hasattr(self.ui, "table_clips"):
            return health.assess_clip_health(clip_path or "")

        norm = os.path.normpath(clip_path)
        table = self.ui.table_clips

        def _report_from_item(item):
            if not item:
                return None
            row_path = item.data(Qt.UserRole)
            if not row_path or os.path.normpath(row_path) != norm:
                return None
            level = item.data(_CLIP_HEALTH_ROLE)
            issues_raw = item.data(_CLIP_HEALTH_ISSUES_ROLE) or ""
            if not level:
                return None
            issues = [line for line in issues_raw.split("\n") if line]
            try:
                enum_level = health.ClipHealth(level)
            except ValueError:
                enum_level = health.ClipHealth.DEAD
            return health.ClipHealthReport(enum_level, issues)

        # Hot path: current row matches nearly every select/open.
        row = table.currentRow()
        if row >= 0:
            hit = _report_from_item(table.item(row, 0))
            if hit is not None:
                return hit

        for row in range(table.rowCount()):
            hit = _report_from_item(table.item(row, 0))
            if hit is not None:
                return hit
        return health.assess_clip_health(clip_path)

    def get_clip_display_health_report(self, clip_path) -> health.ClipHealthReport:
        """Filesystem health with a Cured overlay when salvage playback was validated."""
        report = self.get_clip_health_report(clip_path)
        if report.level == health.ClipHealth.DEAD and self._is_clip_cured(clip_path):
            issues = list(report.issues)
            issues.append("Salvage playback verified — clip is Cured")
            return health.ClipHealthReport(health.ClipHealth.CURED, issues)
        return report

    def _row_display_health_level(self, item) -> str:
        if item and item.data(_CLIP_CURED_ROLE):
            return health.ClipHealth.CURED.value
        return item.data(_CLIP_HEALTH_ROLE) or health.ClipHealth.HEALTHY.value

    def _clip_is_dead(self, clip_path) -> bool:
        return self.get_clip_health_report(clip_path).level == health.ClipHealth.DEAD

    def _iter_dead_clip_paths(self) -> list:
        if not hasattr(self.ui, "table_clips"):
            return []
        paths = []
        seen = set()
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item:
                continue
            if item.data(_CLIP_CURED_ROLE):
                continue
            if item.data(_CLIP_HEALTH_ROLE) != health.ClipHealth.DEAD.value:
                continue
            path = item.data(Qt.UserRole)
            if not path:
                continue
            norm = os.path.normpath(path)
            if norm in seen:
                continue
            seen.add(norm)
            paths.append(path)
        return paths

    def delete_all_dead_clips(self):
        """Remove every clip classified as dead from disk and refresh the library."""
        dead_paths = self._iter_dead_clip_paths()
        if not dead_paths:
            steempeg_information(self.ui, "Dead Clips", "No dead clips in the library.")
            return

        if not steempeg_question(
            self.ui,
            "Delete ALL Dead Clips",
            f"Permanently delete {len(dead_paths)} dead clip folder(s)?",
            detail="This cannot be undone.",
        ):
            return

        if hasattr(self, "release_media_before_delete_any"):
            self.release_media_before_delete_any(dead_paths)

        deleted_paths: list[str] = []
        failed = []
        for clip_path in dead_paths:
            try:
                if os.path.exists(clip_path):
                    if hasattr(self, "_rmtree_clip_folder"):
                        self._rmtree_clip_folder(clip_path)
                    else:
                        shutil.rmtree(clip_path)
                    logging.info(f"Deleted dead clip folder: {clip_path}")
                if hasattr(self, "_on_queue_source_removed"):
                    self._on_queue_source_removed(clip_path)
                deleted_paths.append(clip_path)
            except Exception as exc:
                logging.error(f"Failed to delete dead clip {clip_path}: {exc}")
                failed.append(os.path.basename(clip_path))

        if deleted_paths and hasattr(self, "_remove_library_clip_paths_from_ui"):
            self._remove_library_clip_paths_from_ui(deleted_paths)
            if hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters()
            if hasattr(self, "_persist_clips_library_snapshot"):
                try:
                    self._persist_clips_library_snapshot()
                except Exception:
                    logging.debug("Clip snapshot persist after dead delete failed", exc_info=True)
        else:
            self.scan_clips()

        if failed:
            steempeg_warning(
                self.ui,
                "Delete ALL Dead Clips",
                f"Deleted {len(dead_paths) - len(failed)} of {len(dead_paths)}.\n"
                f"Could not remove: {', '.join(failed)}",
            )
        else:
            steempeg_information(
                self.ui,
                "Delete ALL Dead Clips",
                f"Removed {len(dead_paths)} dead clip(s).",
            )

    def update_clip_health_button(self):
        if not hasattr(self, "btn_clip_health"):
            return

        # Flat exports (Rendered shelf / Open in Steempeg) — never DASH folder health.
        rendered_path = self._active_rendered_preview_path()
        if rendered_path:
            report = self.get_rendered_display_health_report(rendered_path)
            self._apply_clip_health_button_style(report)
            return

        clip_path = None
        if hasattr(self, "_current_header_clip_path"):
            clip_path = self._current_header_clip_path()
        if not clip_path and hasattr(self.ui, "table_clips") and self.ui.table_clips.currentRow() >= 0:
            item = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0)
            if item:
                clip_path = item.data(Qt.UserRole)

        # Files are not Steam DASH clips — hide rather than assess as empty folders.
        if not clip_path or os.path.isfile(clip_path):
            self.btn_clip_health.hide()
            return

        report = self.get_clip_display_health_report(clip_path)
        self._apply_clip_health_button_style(report)

    def _apply_clip_health_button_style(self, report) -> None:
        from steempeg.ui.player.clip_health_chrome import apply_clip_health_button

        apply_clip_health_button(
            self.btn_clip_health, report,
            pad=getattr(self, "_player_header_status_pad", None) or "4px 12px 4px 10px",
            font_px=int(getattr(self, "_player_header_status_font", 13) or 13),
            icon_px=int(getattr(self, "_player_header_status_icon", 18) or 18),
            min_h=int(getattr(self, "_player_header_status_min_h", 30) or 30),
        )

    def show_clip_health_menu(self):
        rendered_path = self._active_rendered_preview_path()
        if rendered_path:
            self._show_rendered_health_menu(rendered_path)
            return

        clip_path = None
        if hasattr(self, "_current_header_clip_path"):
            clip_path = self._current_header_clip_path()
        if not clip_path and hasattr(self.ui, "table_clips") and self.ui.table_clips.currentRow() >= 0:
            item = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0)
            if item:
                clip_path = item.data(Qt.UserRole)
        if not clip_path or os.path.isfile(clip_path):
            return

        display = self.get_clip_display_health_report(clip_path)
        fs_report = self.get_clip_health_report(clip_path)
        from steempeg.ui.player.clip_health_chrome import build_clip_health_menu

        menu = build_clip_health_menu(self.ui, display)

        if fs_report.level == health.ClipHealth.DEAD:
            menu.addSeparator()
            force_act = menu.addAction("▶️ Force play (salvage)")
            force_act.setToolTip(
                "Best-effort attempt to decode surviving chunks. May show corrupted "
                "video, audio only, or nothing — the clip stays marked Dead."
            )
            force_act.triggered.connect(lambda: self.force_play_dead_clip(clip_path))

            delete_act = menu.addAction("🗑️ Delete clip")
            delete_act.triggered.connect(lambda: self.delete_clip(clip_path))

            dead_count = len(self._iter_dead_clip_paths())
            if dead_count > 0:
                menu.addSeparator()
                bulk_act = menu.addAction(f"🗑️ Delete ALL dead clips ({dead_count})")
                bulk_act.triggered.connect(self.delete_all_dead_clips)

        menu.exec(self.btn_clip_health.mapToGlobal(QPoint(0, self.btn_clip_health.height())))

    def _show_rendered_health_menu(self, file_path: str) -> None:
        display = self.get_rendered_display_health_report(file_path)
        assessment = self._resolve_rendered_health(file_path)
        menu = QMenu(self.ui)
        menu.setStyleSheet(ut.health_menu_stylesheet())

        title_host = QWidget(menu)
        title_row = QHBoxLayout(title_host)
        title_row.setContentsMargins(12, 8, 16, 8)
        title_row.setSpacing(8)
        title_icon = QLabel()
        title_icon.setPixmap(health_icon(display.level, 16).pixmap(16, 16))
        title_icon.setFixedSize(16, 16)
        title_lbl = QLabel(display.label)
        title_lbl.setStyleSheet(
            f"color: {display.color}; font-weight: bold; font-size: 13px;"
            f" font-family: {tok.FONT_APP}; background: transparent;"
        )
        title_row.addWidget(title_icon, 0, Qt.AlignVCenter)
        title_row.addWidget(title_lbl, 0, Qt.AlignVCenter)
        title_row.addStretch(1)
        title_act = QWidgetAction(menu)
        title_act.setDefaultWidget(title_host)
        title_act.setEnabled(True)
        menu.addAction(title_act)
        menu.addSeparator()

        from steempeg.ui.player.clip_health_chrome import add_health_issue_row

        if display.issues:
            for issue in display.issues:
                add_health_issue_row(menu, issue, report_level=display.level)
        else:
            act = menu.addAction("Duration metadata looks consistent.")
            act.setEnabled(False)

        scope = menu.addAction(
            "Scope: duration metadata only — not mid-file A/V corruption."
        )
        scope.setEnabled(False)

        stream_sec = assessment.duration_stream_sec or assessment.duration_sec
        fmt_sec = assessment.duration_format_sec
        if stream_sec or fmt_sec:
            menu.addSeparator()
            detail_parts = []
            if stream_sec:
                detail_parts.append(f"Stream {float(stream_sec):.2f}s")
            if fmt_sec:
                detail_parts.append(f"Container {float(fmt_sec):.2f}s")
            detail = menu.addAction(" · ".join(detail_parts))
            detail.setEnabled(False)

        if stream_sec and assessment.report.level != health.ClipHealth.DEAD:
            menu.addSeparator()
            fix_act = menu.addAction("Fix timeline length (sidecar only)")
            fix_act.setToolTip(
                "Rewrite the .steempeg.json duration so the purple bar matches "
                "stream length. Does not re-encode or repair broken A/V."
            )
            fix_act.triggered.connect(lambda: self.fix_rendered_duration(file_path))

            remux_act = menu.addAction("Remux shortest (container header)")
            remux_act.setToolTip(
                "ffmpeg -c copy -shortest: fix container duration vs real packets "
                "(frozen-tail / Original). Does not fix mid-file corruption."
            )
            remux_act.triggered.connect(lambda: self.remux_rendered_shortest(file_path))

        menu.exec(self.btn_clip_health.mapToGlobal(QPoint(0, self.btn_clip_health.height())))

    def fix_rendered_duration(self, file_path: str) -> None:
        """Rewrite companion duration_sec from stream probe and mark cured."""
        from steempeg.core.rendered_health import apply_assessment_to_companion
        from steempeg.core.rendered_media import is_sane_media_duration

        if not file_path or not os.path.isfile(file_path):
            return
        assessment = self._resolve_rendered_health(file_path, force=True)
        playable = assessment.duration_stream_sec or assessment.duration_sec
        if not is_sane_media_duration(playable):
            steempeg_warning(
                self.ui,
                "Fix duration",
                "Could not read a usable stream duration for this file.",
            )
            return
        apply_assessment_to_companion(
            file_path,
            assessment,
            cured=True,
            cache_dir=getattr(self, "cache_dir", None),
        )
        self._store_rendered_health_cache(file_path, assessment)
        self._refresh_rendered_playback_duration(file_path, float(playable))
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        steempeg_information(
            self.ui,
            "Fix timeline length",
            f"Purple-bar / sidecar duration set to {float(playable):.2f}s.\n\n"
            "This does not repair video or audio content.",
        )

    def remux_rendered_shortest(self, file_path: str) -> None:
        """Remux with -shortest, re-assess, mark cured, reload preview if needed."""
        from steempeg.core.rendered_health import (
            apply_assessment_to_companion,
            remux_shortest,
        )
        from steempeg.core.rendered_media import is_sane_media_duration, resolve_ffmpeg_exe

        if not file_path or not os.path.isfile(file_path):
            return
        if not steempeg_question(
            self.ui,
            "Remux shortest",
            "Re-mux this file with ffmpeg -c copy -shortest?\n\n"
            "Rewrites the container so duration follows real packets "
            "(helps frozen-tail / bad Original headers).\n"
            "Does not re-encode and will not fix mid-file corruption.",
        ):
            return

        ffmpeg_exe = resolve_ffmpeg_exe()
        ok = remux_shortest(file_path, ffmpeg_exe=ffmpeg_exe)
        if not ok:
            steempeg_warning(
                self.ui,
                "Remux shortest",
                "Remux failed. The original file was left unchanged when possible.",
            )
            return

        assessment = self._resolve_rendered_health(file_path, force=True)
        apply_assessment_to_companion(
            file_path,
            assessment,
            cured=True,
            cache_dir=getattr(self, "cache_dir", None),
        )
        self._store_rendered_health_cache(file_path, assessment)
        playable = assessment.duration_stream_sec or assessment.duration_sec
        if is_sane_media_duration(playable):
            self._refresh_rendered_playback_duration(file_path, float(playable))
        playing = getattr(self, "_rendered_media_path", None)
        if playing and os.path.normpath(playing) == os.path.normpath(file_path):
            if hasattr(self, "play_media_file"):
                self.play_media_file(file_path)
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        steempeg_information(
            self.ui,
            "Remux shortest",
            "Container remuxed and duration metadata re-checked.\n"
            "This does not repair mid-file A/V corruption.",
        )

    def _refresh_rendered_playback_duration(self, file_path: str, duration_sec: float) -> None:
        from steempeg.core.rendered_media import is_sane_media_duration

        if not is_sane_media_duration(duration_sec):
            return
        playing = getattr(self, "_rendered_media_path", None)
        if not playing or os.path.normpath(playing) != os.path.normpath(file_path):
            return
        self._rendered_duration_cache = (os.path.normpath(file_path), float(duration_sec))
        if hasattr(self, "_apply_playback_duration"):
            self._apply_playback_duration(float(duration_sec))

    def force_play_dead_clip(
        self, clip_path: str, *, skip_confirm: bool = False, skip_verify: bool = False
    ) -> None:
        """Best-effort salvage preview for a dead clip (user-initiated gamble).

        Tries to synthesize a manifest from surviving chunks when none is playable,
        then forces playback bypassing the dead-clip guard. The clip's health is left
        untouched — a successful force-play does not re-classify it."""
        if not clip_path or not os.path.isdir(clip_path):
            return

        from steempeg.ui.dead_clip_dialogs import (
            DeadClipSalvageDialog,
            DeadClipSalvageFailedDialog,
            dialog_theme,
        )

        if not skip_confirm:
            confirm = DeadClipSalvageDialog(parent=self.ui, **dialog_theme(self))
            try:
                confirmed = bool(confirm.exec() and confirm.accepted_yes)
            finally:
                confirm.deleteLater()
            if not confirmed:
                return

        # Always rebuild a fresh salvage manifest from the *decodable* data on disk
        # (valid init-stream0 + non-empty chunks). We deliberately ignore any stale
        # session_recovered.mpd — playing that when the init is corrupt just opens an
        # empty stream (0 frames / black). recover_orphaned_clip bails without a valid
        # init, so a None result means there is genuinely nothing to decode.
        mpd_override = self._build_salvage_manifest(clip_path)

        if not mpd_override:
            failed_dlg = DeadClipSalvageFailedDialog(parent=self.ui, **dialog_theme(self))
            try:
                failed_dlg.exec()
            finally:
                failed_dlg.deleteLater()
            return

        # Register so get_all_mpd_paths resolves the salvage manifest everywhere
        # (preview + render), then populate render settings from it so the revived
        # clip is renderable. Health stays Dead — this is an explicit user salvage.
        self._register_salvaged_clip(clip_path)
        if skip_verify or self._is_clip_cured(clip_path):
            self._salvage_verify_pending = None
            self._salvage_verify_shown = True
        else:
            self._salvage_verify_pending = os.path.normpath(clip_path)
            self._salvage_verify_shown = False
            self._reset_salvage_playback_evidence(clip_path)
        self.generate_and_play_preview(clip_path, force=True, mpd_override=mpd_override)
        if hasattr(self, "_populate_quality_options_for_clip"):
            self._populate_quality_options_for_clip(clip_path)

    def _register_salvaged_clip(self, clip_path: str) -> None:
        """Remember a clip's built salvage manifests so they resolve for render."""
        if not hasattr(self, "_salvaged_clips"):
            self._salvaged_clips = {}
        mpds = []
        for root, _dirs, files in os.walk(clip_path):
            if "session_salvage.mpd" in files:
                mpds.append(os.path.join(root, "session_salvage.mpd"))
        if mpds:
            norm = os.path.normpath(clip_path)
            self._salvaged_clips[norm] = sorted(mpds)
            memo = getattr(self, "_mpd_paths_memo", None)
            if isinstance(memo, tuple) and memo and memo[0] == norm:
                self._mpd_paths_memo = None

    def _is_salvaged_clip(self, clip_path: str) -> bool:
        return os.path.normpath(clip_path) in getattr(self, "_salvaged_clips", {})

    def _salvage_verified_cache_path(self) -> str:
        return os.path.join(self.cache_dir, "salvage_verified_cache.json")

    def _ensure_salvage_verified_cache(self) -> None:
        if not hasattr(self, "_salvage_verified_cache"):
            self._salvage_verified_cache = json_cache.read_json(
                self._salvage_verified_cache_path(), default={}
            )

    def _save_salvage_verified_cache(self) -> None:
        self._ensure_salvage_verified_cache()
        json_cache.write_json(self._salvage_verified_cache_path(), self._salvage_verified_cache)

    def _clip_folder_mtime(self, clip_path: str) -> float:
        try:
            return os.path.getmtime(clip_path)
        except OSError:
            return 0.0

    def _salvage_manifests_on_disk(self, clip_path: str) -> list[str]:
        mpds: list[str] = []
        for root, _dirs, files in os.walk(clip_path):
            if "session_salvage.mpd" in files:
                mpds.append(os.path.join(root, "session_salvage.mpd"))
        return sorted(mpds)

    def _salvage_verified_entry(self, clip_path: str) -> dict | None:
        self._ensure_salvage_verified_cache()
        norm = os.path.normpath(clip_path)
        entry = self._salvage_verified_cache.get(norm)
        if not entry or not entry.get("cured"):
            return None
        if not os.path.isdir(norm):
            return None
        mtime = self._clip_folder_mtime(norm)
        if not mtime:
            return None
        # Cured is user-verified — marker/thumbnail/cache writes must not revoke it.
        if entry.get("mtime") != mtime:
            entry = dict(entry)
            entry["mtime"] = mtime
            self._salvage_verified_cache[norm] = entry
            self._save_salvage_verified_cache()
        if self._salvage_manifests_on_disk(norm):
            self._register_salvaged_clip(norm)
        return entry

    def _is_clip_cured(self, clip_path: str) -> bool:
        entry = self._salvage_verified_entry(clip_path)
        return bool(entry and entry.get("cured"))

    def _is_salvage_auto_play(self, clip_path: str) -> bool:
        entry = self._salvage_verified_entry(clip_path)
        return bool(entry and entry.get("auto_play"))

    def _reset_salvage_playback_evidence(self, clip_path: str) -> None:
        norm = os.path.normpath(clip_path)
        if not hasattr(self, "_salvage_playback_evidence"):
            self._salvage_playback_evidence = {}
        self._salvage_playback_evidence[norm] = {"max_time_pos": 0.0, "had_frame": False}

    def _record_salvage_playback_evidence(self, clip_path: str | None = None) -> None:
        pending = clip_path or getattr(self, "_salvage_verify_pending", None)
        if not pending:
            return
        norm = os.path.normpath(pending)
        evidence = getattr(self, "_salvage_playback_evidence", {}).get(norm)
        if evidence is None:
            return
        player = getattr(self, "player", None)
        if not player:
            return
        try:
            if bool(getattr(player, "idle_active", True)):
                return
            width = int(getattr(player, "width", 0) or 0)
            time_pos = float(getattr(player, "time_pos", 0) or 0)
            if width > 0:
                evidence["had_frame"] = True
            if time_pos > evidence.get("max_time_pos", 0.0):
                evidence["max_time_pos"] = time_pos
        except Exception:
            return

    def _validate_salvage_playback(self, clip_path: str) -> tuple[bool, str]:
        """Internal check that salvage playback is actually decoding."""
        player = getattr(self, "player", None)
        if not player:
            return False, "Player is not available."

        norm = os.path.normpath(clip_path)
        try:
            if bool(getattr(player, "idle_active", True)):
                return False, "Playback is idle."

            loaded = os.path.normpath(str(getattr(player, "path", "") or ""))
            salvage_mpds = [os.path.normpath(p) for p in self._salvage_manifests_on_disk(clip_path)]
            if salvage_mpds and loaded not in salvage_mpds:
                return False, "The salvage manifest is not the active media."

            width = int(getattr(player, "width", 0) or 0)
            time_pos = float(getattr(player, "time_pos", 0) or 0)
            evidence = getattr(self, "_salvage_playback_evidence", {}).get(norm, {})
            max_time = float(evidence.get("max_time_pos", 0.0) or 0.0)
            had_frame = bool(evidence.get("had_frame"))

            if width > 0 or had_frame:
                return True, ""
            if max(time_pos, max_time) >= 0.35:
                return True, ""
            return False, "No decoded playback was detected."
        except Exception as exc:
            return False, str(exc)

    def _mark_clip_cured(self, clip_path: str, *, auto_play: bool) -> None:
        norm = os.path.normpath(clip_path)
        self._ensure_salvage_verified_cache()
        self._salvage_verified_cache[norm] = {
            "mtime": self._clip_folder_mtime(clip_path),
            "auto_play": bool(auto_play),
            "cured": True,
        }
        self._save_salvage_verified_cache()
        self._register_salvaged_clip(clip_path)
        self._apply_cured_status_to_library_row(clip_path)

    def _resolve_clip_duration_text(self, clip_path: str) -> str:
        """Resolve a clip's display duration from salvage/regular MPD or active playback."""
        if clip_path and os.path.isdir(clip_path):
            salvage_mpds = (
                self._salvage_manifests_on_disk(clip_path)
                if hasattr(self, "_salvage_manifests_on_disk")
                else []
            )
            for mpd_path in salvage_mpds:
                dur = _parse_duration_from_mpd(mpd_path, dead=False)
                if dur not in _CLIP_DURATION_PLACEHOLDERS:
                    return dur
            _has_mpd, _has_chunks, mpd_path = _find_mpd(clip_path)
            dur = _parse_duration_from_mpd(mpd_path, dead=False)
            if dur not in _CLIP_DURATION_PLACEHOLDERS:
                return dur

        preview = getattr(self, "_preview_clip_path", None)
        if (
            clip_path
            and preview
            and os.path.normpath(str(preview)) == os.path.normpath(clip_path)
        ):
            for candidate in (
                getattr(self, "current_clip_duration_sec", None),
                getattr(getattr(self, "player", None), "duration", None),
            ):
                dur = _format_library_duration_sec(candidate)
                if dur:
                    return dur
        return ""

    def _fill_missing_clip_row_duration(
        self,
        clip_path: str,
        duration_sec: float | None = None,
        *,
        duration_str: str = "",
        persist: bool = True,
    ) -> bool:
        """Backfill a missing or placeholder library duration for ``clip_path``."""
        if not clip_path or not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return False
        dur_text = (duration_str or "").strip()
        if dur_text in _CLIP_DURATION_PLACEHOLDERS:
            if duration_sec is not None:
                dur_text = _format_library_duration_sec(duration_sec)
            else:
                dur_text = self._resolve_clip_duration_text(clip_path)
        if dur_text in _CLIP_DURATION_PLACEHOLDERS:
            return False

        norm = os.path.normpath(clip_path)
        table = self.ui.table_clips
        matched = False
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            row_path = item.data(Qt.UserRole)
            if not row_path or os.path.normpath(str(row_path)) != norm:
                continue
            matched = True
            dur_item = table.item(row, 3)
            existing = (dur_item.text() if dur_item else "").strip()
            if existing not in _CLIP_DURATION_PLACEHOLDERS:
                return False
            break
        if not matched:
            return False

        self._on_clip_duration_ready(clip_path, dur_text)
        if persist and hasattr(self, "_persist_clips_library_snapshot"):
            try:
                self._persist_clips_library_snapshot()
            except Exception:
                pass
        return True

    def _apply_cured_status_to_library_row(self, clip_path: str) -> None:
        if not hasattr(self.ui, "table_clips"):
            return
        norm = os.path.normpath(clip_path)
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item:
                continue
            row_path = item.data(Qt.UserRole)
            if row_path and os.path.normpath(row_path) == norm:
                item.setData(_CLIP_CURED_ROLE, True)
                break
        self._fill_missing_clip_row_duration(clip_path, persist=True)
        # Keep Filters → Cured chip in sync (hidden until the first cured row).
        menu = getattr(self, "filter_menu", None)
        if menu is not None and hasattr(menu, "_sync_cured_health_pill"):
            try:
                menu._sync_cured_health_pill()
            except Exception:
                pass
        if hasattr(self, "build_netflix_grid"):
            self.build_netflix_grid()
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()

    def _sync_cured_role_on_item(self, item, clip_path: str) -> None:
        item.setData(_CLIP_CURED_ROLE, bool(self._is_clip_cured(clip_path)))

    def _clear_salvage_verified(self, clip_path: str) -> None:
        norm = os.path.normpath(clip_path)
        self._ensure_salvage_verified_cache()
        if norm in self._salvage_verified_cache:
            del self._salvage_verified_cache[norm]
            self._save_salvage_verified_cache()

    def restore_salvage_verified_clips(self) -> None:
        """Rehydrate salvage manifests for cured clips saved from past sessions."""
        self._ensure_salvage_verified_cache()
        stale: list[str] = []
        changed = False
        for norm, entry in list(self._salvage_verified_cache.items()):
            if not entry.get("cured"):
                stale.append(norm)
                continue
            if not os.path.isdir(norm):
                stale.append(norm)
                continue
            mtime = self._clip_folder_mtime(norm)
            if not mtime:
                stale.append(norm)
                continue
            if entry.get("mtime") != mtime:
                entry = dict(entry)
                entry["mtime"] = mtime
                self._salvage_verified_cache[norm] = entry
                changed = True
            if self._salvage_manifests_on_disk(norm):
                self._register_salvaged_clip(norm)
        for norm in stale:
            del self._salvage_verified_cache[norm]
        if stale or changed:
            self._save_salvage_verified_cache()

    def _offer_salvage_verification(self, clip_path: str) -> None:
        if not clip_path or self._is_clip_cured(clip_path):
            self._salvage_verify_pending = None
            return

        from steempeg.ui.dead_clip_dialogs import (
            DeadClipSalvageVerifyDialog,
            dialog_theme,
            show_clip_cured_dialog,
        )
        from steempeg.ui.message_dialog import steempeg_warning

        dlg = DeadClipSalvageVerifyDialog(parent=self.ui, **dialog_theme(self))
        try:
            accepted = bool(dlg.exec() and dlg.accepted_yes)
            always_play = dlg.always_play_salvage() if accepted else False
        finally:
            dlg.deleteLater()
        if accepted:
            ok, reason = self._validate_salvage_playback(clip_path)
            if ok:
                self._mark_clip_cured(clip_path, auto_play=always_play)
                show_clip_cured_dialog(self.ui)
            else:
                steempeg_warning(
                    self.ui,
                    "Could not verify playback",
                    "Playback was not confirmed by the internal check, so this clip "
                    "was not marked Cured.\n\n"
                    f"{reason}",
                )
        self._salvage_verify_pending = None

    def _maybe_offer_salvage_verification(self) -> None:
        pending = getattr(self, "_salvage_verify_pending", None)
        if not pending or getattr(self, "_salvage_verify_shown", False):
            return
        try:
            player = getattr(self, "player", None)
            if not player or not getattr(player, "path", None):
                return
            playing = not bool(getattr(player, "idle_active", True))
            has_frame = bool(getattr(player, "width", 0))
        except Exception:
            return
        if not playing and not has_frame:
            return
        self._record_salvage_playback_evidence(clip_path=pending)
        self._salvage_verify_shown = True
        clip_path = pending
        self._salvage_verify_pending = None
        self._offer_salvage_verification(clip_path)

    def _clip_can_queue(self, clip_path: str) -> bool:
        if not self._clip_is_dead(clip_path):
            return True
        return self._is_clip_cured(clip_path)

    def _build_salvage_manifest(self, clip_path: str):
        """Write a scanner-invisible salvage manifest from orphaned chunks.

        For a folder whose own init-stream0 is missing/corrupt, borrow a valid init
        from a healthy clip of the same game (Steam records with consistent per-title
        encoder settings, so the SPS/PPS usually matches). The borrowed init is copied
        in as init-stream0-salvage.m4s (non-destructive) and referenced by the salvage
        manifest. Returns the manifest path, or None if there is nothing to decode."""
        from steempeg.core.dash import repair
        from steempeg.core.rendered_media import parse_app_id_from_clip_folder

        app_id = parse_app_id_from_clip_folder(os.path.basename(clip_path))
        donor_init = None  # resolved lazily, only if some folder needs it

        for root, _dirs, files in os.walk(clip_path):
            if not any(f.startswith("chunk-stream0-") and f.endswith(".m4s") for f in files):
                continue

            own_init = os.path.join(root, "init-stream0.m4s")
            own_ok = os.path.isfile(own_init) and os.path.getsize(own_init) >= 100

            try:
                if own_ok:
                    path = repair.recover_orphaned_clip(
                        root, out_name="session_salvage.mpd", probe_resolution=True,
                    )
                else:
                    if donor_init is None:
                        donor_init = self._find_donor_init(app_id, exclude=clip_path)
                    if not donor_init:
                        continue
                    borrowed = os.path.join(root, "init-stream0-salvage.m4s")
                    shutil.copy2(donor_init, borrowed)
                    logging.info("Salvage: borrowed init %s -> %s", donor_init, root)
                    path = repair.recover_orphaned_clip(
                        root,
                        out_name="session_salvage.mpd",
                        video_init_name="init-stream0-salvage.m4s",
                        require_valid_init=False,
                        probe_resolution=True,
                    )
            except Exception as exc:
                logging.warning("Salvage manifest build failed for %s: %s", root, exc)
                path = None
            if path:
                return path
        return None

    def _find_valid_init0(self, clip_path: str):
        """First valid (>=100B) init-stream0.m4s anywhere inside a clip folder."""
        for root, _dirs, files in os.walk(clip_path):
            if "init-stream0.m4s" in files:
                p = os.path.join(root, "init-stream0.m4s")
                try:
                    if os.path.getsize(p) >= 100:
                        return p
                except OSError:
                    continue
        return None

    def _find_donor_init(self, app_id, exclude: str = ""):
        """Find a valid init-stream0.m4s for this game.

        Order: healthy same-game library clip → bundled ``assets/donors/<app_id>/``.
        """
        if not app_id:
            return None
        exclude_norm = os.path.normpath(exclude) if exclude else ""
        if hasattr(self.ui, "table_clips"):
            for row in range(self.ui.table_clips.rowCount()):
                item = self.ui.table_clips.item(row, 0)
                if not item:
                    continue
                path = item.data(Qt.UserRole)
                if not path or not os.path.isdir(path):
                    continue
                if exclude_norm and os.path.normpath(path) == exclude_norm:
                    continue
                from steempeg.core.rendered_media import parse_app_id_from_clip_folder
                if parse_app_id_from_clip_folder(os.path.basename(path)) != app_id:
                    continue
                report = self.get_clip_health_report(path)
                if report.level == health.ClipHealth.DEAD:
                    continue
                donor = self._find_valid_init0(path)
                if donor:
                    logging.info("Donor init for %s found in library %s", app_id, path)
                    return donor

        from steempeg.core.dash.donors import find_bundled_donor_init

        bundled = find_bundled_donor_init(app_id)
        if bundled:
            logging.info("Donor init for %s using bundled pack", app_id)
            return bundled
        return None

    def _populate_library_context_menu(self, menu, clip_paths: list):
        count = len(clip_paths)
        if count == 0:
            return

        self._library_menu_queue_action = None
        self._library_menu_queue_paths = None

        queueable = [p for p in clip_paths if self._clip_can_queue(p)]

        if queueable:
            count_q = len(queueable)
            queue_label = "📋 Add to queue" if count_q == 1 else f"📋 Add to queue ({count_q})"
            action_queue = menu.addAction(queue_label)
            action_queue.setData("add_to_queue")
            if len(queueable) < len(clip_paths):
                action_queue.setToolTip(
                    "Unverified dead clips in the selection will be skipped"
                )
            action_queue.triggered.connect(
                lambda _checked=False, paths=list(queueable): self.add_clips_to_render_queue(paths)
            )
            self._library_menu_queue_action = action_queue
            self._library_menu_queue_paths = list(queueable)
            menu.hovered.connect(self._on_library_context_hovered)
            menu.aboutToShow.connect(self._on_library_context_shown)
            menu.aboutToHide.connect(self._on_library_context_hidden)

        self._populate_tags_submenu(menu, "clips", clip_paths)
        self._populate_note_menu_action(menu, "clips", clip_paths)

        menu.addSeparator()
        action_open = menu.addAction("📂 Open in folder")
        action_delete = menu.addAction("🗑️ Delete Clip" if count == 1 else f"🗑️ Delete Clips ({count})")

        if count == 1:
            clip_path = clip_paths[0]
            action_open.triggered.connect(lambda: self.open_clip_folder(clip_path))
            action_delete.triggered.connect(lambda: self.delete_clip(clip_path))
        else:
            paths = list(clip_paths)
            action_open.triggered.connect(lambda: self.open_clip_folders(paths))
            action_delete.triggered.connect(lambda: self.delete_clips(paths))

    def _clip_cards_for_keys(self, keys: set[str]) -> list:
        """Grid ClipCards whose clip path is in ``keys``."""
        if not keys or not hasattr(self, "grid_clips"):
            return []
        found = []
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if self._grid_item_clip_key(item) not in keys:
                continue
            card = self.grid_clips.itemWidget(item)
            if isinstance(card, ClipCard):
                found.append(card)
        return found

    def _arm_library_context_cards(self, paths: list) -> None:
        """Light every card the menu covers. A multi-selection lights all of them."""
        self._disarm_library_context_cards()
        keys = [self._clip_key(path) for path in paths if path]
        self._library_context_card_keys = keys
        for card in self._clip_cards_for_keys(set(keys)):
            card.set_context_target(True)

    def _context_menu_cards(self) -> list:
        keys = getattr(self, "_library_context_card_keys", None) or []
        return self._clip_cards_for_keys(set(keys))

    def _set_context_card_blink(self, blinking: bool) -> None:
        """Breathe every card in the open menu, not only the one under the cursor."""
        for card in self._context_menu_cards():
            card.set_context_blink(bool(blinking))
        for card in getattr(self, "_media_context_cards", None) or []:
            if not hasattr(card, "set_context_blink"):
                continue
            try:
                card.set_context_blink(bool(blinking))
            except RuntimeError:
                pass

    def _disarm_library_context_cards(self) -> None:
        keys = list(getattr(self, "_library_context_card_keys", None) or [])
        self._library_context_card_keys = []
        for card in self._clip_cards_for_keys(set(keys)):
            card.set_context_target(False)

    def _run_library_context_menu(self, menu, anchor, paths: list) -> None:
        """Show the menu. Every covered card stays lit until the menu closes."""
        self._arm_library_context_cards(paths)
        try:
            menu.exec(anchor)
        finally:
            self._disarm_library_context_cards()

    def _on_library_context_shown(self) -> None:
        QTimer.singleShot(0, self._peek_queue_if_cursor_on_add_action)

    def _peek_queue_if_cursor_on_add_action(self) -> None:
        action = getattr(self, "_library_menu_queue_action", None)
        paths = getattr(self, "_library_menu_queue_paths", None) or []
        if action is None or not paths:
            self._set_context_card_blink(False)
            return
        menu = action.parent()
        if not isinstance(menu, QMenu):
            return
        try:
            at = menu.actionAt(menu.mapFromGlobal(QCursor.pos()))
        except RuntimeError:
            return
        on_add = at is action
        self._set_context_card_blink(on_add)
        if on_add:
            self._peek_hover_queue_for_add(paths)

    def _on_library_context_hovered(self, action) -> None:
        target = getattr(self, "_library_menu_queue_action", None)
        paths = getattr(self, "_library_menu_queue_paths", None) or []
        on_add = target is not None and action is target
        self._set_context_card_blink(on_add)
        if on_add:
            self._peek_hover_queue_for_add(paths)
        else:
            self._clear_hover_queue_add_peek()

    def _on_library_context_hidden(self) -> None:
        self._library_menu_queue_action = None
        self._library_menu_queue_paths = None
        self._clear_hover_queue_add_peek()
        self._set_context_card_blink(False)

    def _peek_hover_queue_for_add(self, clip_paths: list) -> None:
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is not None and hasattr(ctrl, "peek_add_to_queue"):
            try:
                ctrl.peek_add_to_queue(list(clip_paths or []))
                return
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "set_add_peek"):
            try:
                panel.set_add_peek(list(clip_paths or []))
            except RuntimeError:
                pass

    def _clear_hover_queue_add_peek(self) -> None:
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is not None and hasattr(ctrl, "clear_add_peek"):
            try:
                ctrl.clear_add_peek()
                return
            except RuntimeError:
                pass
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "clear_add_peek"):
            try:
                panel.clear_add_peek()
            except RuntimeError:
                pass

    def sync_grid_from_table_selection(self):
        """Mirror multi-selection from the list into the grid."""
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            return
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        selected_keys = self._table_selected_clip_keys()

        self.grid_clips.blockSignals(True)
        self.grid_clips.clearSelection()
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if self._grid_item_clip_key(item) in selected_keys:
                item.setSelected(True)
        self.grid_clips.blockSignals(False)
        self._sync_grid_card_visuals()
        row = self.ui.table_clips.currentRow()
        if row >= 0:
            cell = self.ui.table_clips.item(row, 0)
            if cell:
                self._saved_clips_selection_path = cell.data(Qt.UserRole) or ""

    def _sync_grid_card_visuals(self) -> None:
        """Paint selection on ClipCard widgets for every selected table row."""
        if not hasattr(self, 'grid_clips'):
            return
        selected_keys: set[str] = set()
        if (
            getattr(self, "_library_panel_mode", "clips") == "clips"
            and hasattr(self.ui, "table_clips")
        ):
            selected_keys = self._table_selected_clip_keys()
        prev = getattr(self, "_clips_visual_selected_rows", None)
        # Fast path: bookkeeping matches. Still scan for ghost rings — tab
        # restore / viewport rematerialize can leave `_selected` on a card
        # that bookkeeping no longer tracks.
        if prev == selected_keys:
            ghost = False
            for i in range(self.grid_clips.count()):
                item = self.grid_clips.item(i)
                if item is None:
                    continue
                card = self.grid_clips.itemWidget(item)
                if isinstance(card, ClipCard) and bool(
                    getattr(card, "_selected", False)
                ) != (self._grid_item_clip_key(item) in selected_keys):
                    ghost = True
                    break
            if not ghost:
                return
        for i in range(self.grid_clips.count()):
            item = self.grid_clips.item(i)
            if item is None:
                continue
            card = self.grid_clips.itemWidget(item)
            if not isinstance(card, ClipCard):
                continue
            want = self._grid_item_clip_key(item) in selected_keys
            if bool(getattr(card, "_selected", False)) != want:
                card.set_selected(want)
        self._clips_visual_selected_rows = set(selected_keys)

    @staticmethod
    def _clip_key(path) -> str:
        return os.path.normcase(os.path.normpath(str(path))) if path else ""

    def _grid_item_clip_key(self, item) -> str:
        return self._clip_key(item.data(Qt.UserRole + 1)) if item is not None else ""

    def _table_selected_clip_keys(self) -> set[str]:
        """Selected clips by path — row ids drift whenever the table re-orders."""
        table = getattr(self.ui, "table_clips", None)
        sm = table.selectionModel() if table is not None else None
        if sm is None:
            return set()
        keys: set[str] = set()
        for idx in sm.selectedRows():
            cell = table.item(idx.row(), 0)
            key = self._clip_key(cell.data(Qt.UserRole)) if cell is not None else ""
            if key:
                keys.add(key)
        return keys

    def sync_table_from_grid_selection(self, *, keep_current_cell: bool = False) -> None:
        """Mirror multi-selection from the grid into the list."""
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        selected_items = self.grid_clips.selectedItems()
        table = self.ui.table_clips
        if not selected_items:
            table.blockSignals(True)
            table.clearSelection()
            table.blockSignals(False)
            return

        wanted = {self._grid_item_clip_key(item) for item in selected_items}
        wanted.discard("")
        rows = []
        for row in range(table.rowCount()):
            cell = table.item(row, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) in wanted:
                rows.append(row)

        selection = QItemSelection()
        for row in rows:
            if row < 0 or row >= table.rowCount():
                continue
            selection.select(
                table.model().index(row, 0),
                table.model().index(row, table.columnCount() - 1),
            )

        table.blockSignals(True)
        table.selectionModel().clearSelection()
        if not selection.isEmpty():
            table.selectionModel().select(selection, QItemSelectionModel.SelectionFlag.Select)
            current_row = table.currentRow()
            if not keep_current_cell or current_row not in rows:
                # NoUpdate: setCurrentCell reads live modifiers — held Ctrl toggled a row.
                table.selectionModel().setCurrentIndex(
                    table.model().index(rows[0], 0),
                    QItemSelectionModel.SelectionFlag.NoUpdate,
                )
        table.blockSignals(False)

    def _schedule_clips_selection_preview(self) -> None:
        """Open/load the selected clip after press anim + selection chrome.

        Clip open (XML / remux / MPV) is slow; it must not run on the mouse-press
        stack or even on the same tick as selection chrome. Delay past
        CARD_PRESS_DURATION_MS so the press scale can paint; a generation token
        drops stale loads when the user spam-clicks.

        Multi-select modifiers are checked here (not inside the deferred tick) so
        releasing Ctrl/Shift before the timer fires cannot thrash the preview.
        """
        if QApplication.keyboardModifiers() & self._MULTI_SELECT_MODIFIERS:
            self.update_playback_badge()
            self._update_start_button_label()
            return
        self._clips_preview_gen = getattr(self, "_clips_preview_gen", 0) + 1
        gen = self._clips_preview_gen
        delay_ms = max(16, int(tok.CARD_PRESS_DURATION_MS))
        QTimer.singleShot(delay_ms, lambda g=gen: self._run_clips_selection_preview(g))

    def _show_pending_clip_open_loading(self) -> None:
        """Card busy feedback just before deferred open work runs."""
        if not hasattr(self, "set_clip_open_loading"):
            return
        if not hasattr(self.ui, "table_clips"):
            return
        row = self.ui.table_clips.currentRow()
        if row < 0:
            return
        cell = self.ui.table_clips.item(row, 0)
        if cell is None:
            return
        path = cell.data(Qt.UserRole)
        if not path:
            return
        # Resolve from this path — never pass a stale `_selected_queue_job_id`
        # from a previous queue card (that painted % on the wrong hosts).
        job_id = None
        if hasattr(self, "_resolve_queue_job_for_library_clip"):
            job = self._resolve_queue_job_for_library_clip(path)
            if job is not None:
                job_id = job.id
        self.set_clip_open_loading(path, job_id=job_id)
        # Paint spinner before synchronous XML / remux / MPV work blocks the UI.
        if hasattr(self, "grid_clips") and self.grid_clips is not None:
            try:
                self.grid_clips.viewport().repaint()
            except RuntimeError:
                pass

    def _cancel_pending_clips_preview(self) -> None:
        """Bump the open-generation token and clear any card open-spinner."""
        self._clips_preview_gen = getattr(self, "_clips_preview_gen", 0) + 1
        self._clips_quality_gen = getattr(self, "_clips_quality_gen", 0) + 1
        self._preview_post_open_gen = getattr(self, "_preview_post_open_gen", 0) + 1
        self._timeline_markers_load_gen = getattr(self, "_timeline_markers_load_gen", 0) + 1
        self._clip_size_label_gen = getattr(self, "_clip_size_label_gen", 0) + 1
        # Invalidate in-flight MPV/remux/reveal work from a superseded click.
        self._media_switch_gen = getattr(self, "_media_switch_gen", 0) + 1
        self._pending_preview_post_open = None
        self._pending_quality_populate = None
        self._deferred_quality_populate = None
        self._pending_timeline_thumbs = None
        # Bumping media gen orphans the soft 800ms finish — clear BOTH gates here
        # or a cancelled rapid switch leaves _is_switching stuck and ignores clicks.
        self._is_switching = False
        self._awaiting_first_frame = False
        progressive = getattr(self, "_progressive_remux", None)
        if progressive is not None:
            try:
                _gen, job = progressive
                if hasattr(job, "abort"):
                    job.abort()
            except Exception:
                pass
            self._progressive_remux = None
        if hasattr(self, "_stop_timeline_thumb_batch"):
            try:
                self._stop_timeline_thumb_batch()
            except Exception:
                pass
        if hasattr(self, "_stop_timeline_markers_worker"):
            try:
                self._stop_timeline_markers_worker()
            except Exception:
                pass
        if hasattr(self, "clear_clip_open_loading"):
            self.clear_clip_open_loading()

    def _run_clips_selection_preview(self, gen: int) -> None:
        """Latest scheduled clip open wins; ignore superseded spam-clicks."""
        if gen != getattr(self, "_clips_preview_gen", 0):
            return
        # Spinner first (ends press-snapshot hide), then heavy open.
        self._show_pending_clip_open_loading()
        self.update_quality_options()

    def _defer_grid_select_item(self, item, event=None) -> None:
        """Schedule grid selection off the ClipCard mouse-press stack.

        Press anim + first paint must finish returning before table sync /
        purple ring / clip open. Capture modifiers now — keys may be released
        before the timer fires.
        """
        mods = self._event_modifiers(event)
        self._clips_card_select_gen = getattr(self, "_clips_card_select_gen", 0) + 1
        self._clips_selection_priority_until = time.monotonic() + _CLIP_SELECTION_PRIORITY_S
        # Invalidate any pending open immediately so spam-clicks don't start a
        # stale load while the new selection is still queued.
        self._cancel_pending_clips_preview()
        gen = self._clips_card_select_gen
        QTimer.singleShot(
            0, lambda g=gen, it=item, m=mods: self._run_deferred_grid_select(g, it, m)
        )

    def _run_deferred_grid_select(self, gen: int, item, mods) -> None:
        if gen != getattr(self, "_clips_card_select_gen", 0):
            return
        try:
            if item is None or not hasattr(self, "grid_clips") or self.grid_clips is None:
                return
            # Drop stale callbacks after a library rebuild destroyed the item.
            _ = item.data(Qt.UserRole)
        except RuntimeError:
            return
        self._grid_select_item(item, mods=mods)

    def _publish_grid_selection(self, *, update_preview: bool = True) -> None:
        """Mirror grid selection into the table; reload preview only on plain LMB clicks."""
        if not self._clips_library_accepts_selection():
            return
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            return
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        self._saved_rendered_selection_path = ""
        if not self.grid_clips.selectedItems():
            self.sync_table_from_grid_selection()
            self._sync_grid_card_visuals()
            return
        self.sync_table_from_grid_selection(keep_current_cell=not update_preview)
        # Selection chrome first — do not wait on generate_and_play_preview.
        self._sync_grid_card_visuals()
        if hasattr(self, "grid_clips") and self.grid_clips is not None:
            # Paint the purple ring before the delayed clip open starts.
            self.grid_clips.viewport().repaint()
        row = self.ui.table_clips.currentRow()
        if row >= 0:
            cell = self.ui.table_clips.item(row, 0)
            if cell:
                self._saved_clips_selection_path = cell.data(Qt.UserRole) or ""
        if update_preview and hasattr(self.ui, 'table_clips') and self.ui.table_clips.currentRow() >= 0:
            self._schedule_clips_selection_preview()
        else:
            # Multi-select / no preview — drop any pending open from a prior plain click.
            self._cancel_pending_clips_preview()

    def _on_clips_table_item_clicked(self, item) -> None:
        """Re-click on the already-selected table row is a no-op (clip already open)."""
        return

    def _list_widget_item_index(self, list_widget, item) -> int:
        """Linear list index — QListWidget::row() is wrong in multi-column IconMode."""
        if item is None:
            return -1
        return list_widget.indexFromItem(item).row()

    @staticmethod
    def _event_modifiers(event=None):
        mods = QApplication.keyboardModifiers()
        if event is not None:
            mods |= event.modifiers()
        return mods

    _MULTI_SELECT_MODIFIERS = Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier
    _TOGGLE_SELECT_MODIFIERS = Qt.ControlModifier | Qt.AltModifier

    def _table_apply_click_modifiers(self, table, pos, mods) -> None:
        """Ctrl/Alt toggle or Shift-range select a table row (Ctrl/Alt/Shift+LMB)."""
        if table is None:
            return
        index = table.indexAt(pos)
        if not index.isValid():
            return
        sm = table.selectionModel()
        model = table.model()
        if sm is None or model is None:
            return
        if (mods & self._TOGGLE_SELECT_MODIFIERS) and not (mods & Qt.ShiftModifier):
            sm.select(
                index,
                QItemSelectionModel.SelectionFlag.Toggle
                | QItemSelectionModel.SelectionFlag.Rows,
            )
            sm.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)
            return
        if mods & Qt.ShiftModifier:
            from PySide6.QtCore import QItemSelection

            anchor = table.currentIndex()
            if not anchor.isValid():
                anchor = index
            lo, hi = sorted((anchor.row(), index.row()))
            selection = QItemSelection()
            last_col = max(0, table.columnCount() - 1)
            for row in range(lo, hi + 1):
                if table.isRowHidden(row):
                    continue
                selection.select(model.index(row, 0), model.index(row, last_col))
            sm.select(
                selection,
                QItemSelectionModel.SelectionFlag.ClearAndSelect
                | QItemSelectionModel.SelectionFlag.Rows,
            )
            sm.setCurrentIndex(index, QItemSelectionModel.SelectionFlag.NoUpdate)

    def _grid_select_item(
        self, item, event=None, *, force_single: bool = False, mods=None
    ) -> None:
        """LMB selection for grid cards — setItemWidget breaks default Qt hit-testing."""
        if not self._clips_library_accepts_selection():
            return
        grid = self.grid_clips
        if mods is None:
            mods = self._event_modifiers(event)
        if force_single:
            mods = Qt.NoModifier

        is_multi = bool(mods & self._MULTI_SELECT_MODIFIERS) and not force_single
        update_preview = not is_multi
        idx = self._list_widget_item_index(grid, item)

        self._grid_select_in_progress = True
        try:
            grid.blockSignals(True)
            if mods & self._TOGGLE_SELECT_MODIFIERS:
                item.setSelected(not item.isSelected())
            elif mods & Qt.ShiftModifier:
                anchor_idx = getattr(self, '_grid_anchor_index', -1)
                if anchor_idx < 0:
                    anchor_idx = idx
                lo, hi = sorted((anchor_idx, idx))
                grid.clearSelection()
                for i in range(lo, hi + 1):
                    row_item = grid.item(i)
                    if row_item and not row_item.isHidden():
                        row_item.setSelected(True)
            else:
                # Already the open clip — ignore the click (no reload) unless the
                # first-frame / switching gate is stuck (Linux rapid-switch hang).
                # Queue encode must not count as «open»: it used to stamp
                # ``_preview_clip_path`` while the idle poster stayed up, so this
                # guard swallowed every re-click until a queue card was activated.
                clip_path = item.data(Qt.UserRole + 1)
                if (
                    update_preview
                    and clip_path
                    and hasattr(self, "_norm_clip_path_key")
                    and self._norm_clip_path_key(clip_path)
                    == self._norm_clip_path_key(
                        getattr(self, "_preview_clip_path", None)
                    )
                ):
                    really_open = False
                    if hasattr(self, "_is_clip_actively_previewing"):
                        try:
                            really_open = bool(
                                self._is_clip_actively_previewing(clip_path)
                            )
                        except Exception:
                            really_open = False
                    elif hasattr(self, "_player_has_open_clip"):
                        try:
                            really_open = bool(self._player_has_open_clip())
                        except Exception:
                            really_open = False
                    stuck = bool(
                        getattr(self, "_is_switching", False)
                        or getattr(self, "_awaiting_first_frame", False)
                    )
                    if stuck:
                        logging.info(
                            "Same-clip re-click while switch stuck — "
                            "clearing gates and reopening: %s",
                            clip_path,
                        )
                        if hasattr(self, "_clear_preview_switch_gates"):
                            self._clear_preview_switch_gates()
                        else:
                            self._is_switching = False
                            self._awaiting_first_frame = False
                        # Fall through to reload so timeline/thumbs recover.
                    elif (
                        really_open
                        and hasattr(self, "_queue_is_active")
                        and self._queue_is_active()
                        and hasattr(self, "render_queue")
                        and self.render_queue.find_by_clip_path(clip_path)
                    ):
                        # Queued clip (including duplicates): let the normal
                        # selection path activate its remembered queue job.
                        logging.info(
                            "Same-clip library click while queued — "
                            "activating queue job: %s",
                            clip_path,
                        )
                    elif really_open:
                        logging.debug(
                            "Same-clip click ignored (already previewing): %s",
                            clip_path,
                        )
                        item.setSelected(True)
                        grid.blockSignals(False)
                        self._grid_select_in_progress = False
                        if hasattr(self, "_sync_grid_card_visuals"):
                            self._sync_grid_card_visuals()
                        return
                    else:
                        logging.info(
                            "Same-clip path stamped but player idle — opening: %s",
                            clip_path,
                        )
                        # Fall through to open for real.
                grid.clearSelection()
                item.setSelected(True)

            if not (mods & self._MULTI_SELECT_MODIFIERS):
                self._grid_anchor_index = idx
                self._grid_anchor_item = item

            grid.blockSignals(False)
        finally:
            self._grid_select_in_progress = False

        self._publish_grid_selection(update_preview=update_preview)

    def _handle_grid_card_context_menu(self, item, event) -> None:
        # RMB only opens the menu (multi-select is Ctrl/Alt/Shift+LMB).
        # Prefer the known card item — itemAt(mapFromGlobal) misses the first
        # filtered / top-row card when the hit lands on chrome, gap, or badge.
        if not self._clips_library_accepts_selection():
            return
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        clip_paths = self._context_menu_clip_paths_from_grid_item(item)
        if not clip_paths:
            viewport_pos = self.grid_clips.viewport().mapFromGlobal(
                event.globalPosition().toPoint()
            )
            clip_paths = self._context_menu_clip_paths_grid(viewport_pos)
        if not clip_paths:
            return

        menu = QMenu(self.grid_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())
        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            event.globalPosition().toPoint(),
            clip_paths,
        )

    def _handle_grid_viewport_press(self, event) -> bool:
        if not self._clips_library_accepts_selection():
            return True
        if event.button() != Qt.LeftButton:
            return False

        pos = event.position().toPoint()
        item = self.grid_clips.itemAt(pos)
        if item is None:
            # Clicking empty space inside the grid keeps the current selection
            # (the purple outline stays); only clicking another card changes it.
            return True

        card = self.grid_clips.itemWidget(item)
        if card is None:
            card = self._materialize_clip_grid_item(item)
        if card is not None:
            card.begin_external_press(event.globalPosition().toPoint(), event.modifiers())
        return True

    def show_grid_context_menu(self, pos):
        """ Pop-up menu for the grid """
        if not self._clips_library_accepts_selection():
            return
        clip_paths = self._context_menu_clip_paths_grid(pos)
        if not clip_paths:
            return

        # Keep QMenu's own native popup flags (Qt.Popup). Overriding them with a
        # translucent frameless window made the menu a layered top-level that
        # wouldn't close on focus loss and slid behind the main window.
        menu = QMenu(self.grid_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())

        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            self.grid_clips.viewport().mapToGlobal(pos),
            clip_paths,
        )

    def show_clip_context_menu(self, pos):
        """ Pop-up menu for a standard list (List/Table) """
        if not self._clips_library_accepts_selection():
            return
        clip_paths = self._context_menu_clip_paths_table(pos)
        if not clip_paths:
            return

        # See show_grid_context_menu: keep the native Qt.Popup flags so the menu
        # closes correctly instead of lingering behind the window.
        menu = QMenu(self.ui.table_clips)
        ut.set_stylesheet_if_changed(menu, ut.context_menu_stylesheet())

        self._populate_library_context_menu(menu, clip_paths)
        self._run_library_context_menu(
            menu,
            self.ui.table_clips.viewport().mapToGlobal(pos),
            clip_paths,
        )

    def open_clip_folder(self, clip_path):
        """Open the clip folder in the file manager with the clip folder selected."""
        from steempeg.infra.paths import reveal_in_file_manager

        try:
            reveal_in_file_manager(clip_path)
        except Exception as e:
            logging.error(f"Failed to open folder: {e}")

    def open_clip_folders(self, clip_paths) -> None:
        """Reveal several clips at once — one Explorer window per parent, all selected."""
        from steempeg.infra.paths import reveal_many_in_file_manager

        try:
            reveal_many_in_file_manager(list(clip_paths))
        except Exception as e:
            logging.error(f"Failed to open folders: {e}")

    def _rmtree_clip_folder(self, clip_path: str, *, attempts: int = 6) -> None:
        """``shutil.rmtree`` with release + short retries for WinError 32 locks."""
        import time

        if not clip_path or not os.path.exists(clip_path):
            return

        last_exc: Exception | None = None
        for attempt in range(max(1, attempts)):
            try:
                shutil.rmtree(clip_path)
                return
            except FileNotFoundError:
                return
            except OSError as exc:
                last_exc = exc
                winerr = getattr(exc, "winerror", None)
                # 32 = sharing violation; 5 = access denied (sometimes same lock family)
                if winerr not in (32, 5) and not isinstance(exc, PermissionError):
                    raise
                logging.warning(
                    "Delete clip retry %s/%s after lock: %s",
                    attempt + 1,
                    attempts,
                    exc,
                )
                if hasattr(self, "release_media_before_delete"):
                    self.release_media_before_delete(clip_path)
                app = QApplication.instance()
                if app is not None:
                    app.processEvents()
                time.sleep(0.05 * (attempt + 1))
        if last_exc is not None:
            raise last_exc

    def delete_clip(self, clip_path):
        """ Prompts for confirmation and deletes the clip folder permanently. """
        self.delete_clips([clip_path])

    def delete_clips(self, clip_paths) -> None:
        """One confirmation, then delete every clip folder and fade their cards together."""
        clip_paths = [p for p in clip_paths if p]
        if not clip_paths:
            return
        count = len(clip_paths)
        confirm = True
        try:
            from steempeg.ui.settings_prefs import load_confirm_before_delete

            settings = {}
            if hasattr(self, "load_user_settings"):
                settings = self.load_user_settings() or {}
            confirm = load_confirm_before_delete(settings)
        except Exception:
            confirm = True
        if count == 1:
            title, question = "Delete Clip", "Are you sure you want to delete this clip?"
            detail = "This will permanently delete the folder and all its contents.\nThis cannot be undone!"
        else:
            title, question = "Delete Clips", f"Are you sure you want to delete {count} clips?"
            detail = "This will permanently delete their folders and all contents.\nThis cannot be undone!"
        if confirm and not steempeg_confirm_delete(self.ui, title, question, detail=detail):
            return

        deleted: list[str] = []
        failures: list[tuple[str, Exception]] = []
        for clip_path in clip_paths:
            try:
                self._delete_clip_folder_now(clip_path)
                deleted.append(clip_path)
            except Exception as e:
                logging.error(f"Failed to delete clip {clip_path}: {e}")
                failures.append((clip_path, e))

        if deleted:
            # Surgical UI drop — full scan_clips() re-applied filters mid-rebuild and
            # looked like “only ~20 clips” until Refresh wiped the filter.
            if hasattr(self, "_remove_library_clip_paths_from_ui"):
                def _drop_from_ui() -> None:
                    try:
                        self._remove_library_clip_paths_from_ui(deleted)
                        live = getattr(self, "_clip_live_paths", None)
                        if isinstance(live, set):
                            for path in deleted:
                                live.discard(os.path.normcase(os.path.normpath(path)))
                        if hasattr(self, "reapply_saved_library_filters"):
                            self.reapply_saved_library_filters()
                        if hasattr(self, "_persist_clips_library_snapshot"):
                            try:
                                self._persist_clips_library_snapshot()
                            except Exception:
                                logging.debug("Clip snapshot persist after delete failed", exc_info=True)
                    except Exception:
                        logging.exception("Library UI drop after delete failed")

                self._fade_out_clip_cards(deleted, _drop_from_ui)
            else:
                self.scan_clips()

            if hasattr(self.ui, 'label_short_summary'):
                if hasattr(self, "_sync_queue_player_and_dash_chrome"):
                    self._sync_queue_player_and_dash_chrome()
                elif hasattr(self, 'reset_bottom_summary'):
                    self.reset_bottom_summary()
            if hasattr(self.ui, 'label_detailed_summary'):
                self.ui.label_detailed_summary.setText("Waiting for clip selection...")

        if failures:
            if len(failures) == 1:
                message = (
                    "Failed to delete the clip.\nIt might be in use by another program.\n\n"
                    f"{failures[0][1]}"
                )
            else:
                names = "\n".join(os.path.basename(os.path.normpath(p)) for p, _ in failures[:8])
                more = f"\n…and {len(failures) - 8} more" if len(failures) > 8 else ""
                message = (
                    f"Failed to delete {len(failures)} of {count} clips.\n"
                    f"They might be in use by another program.\n\n{names}{more}"
                )
            steempeg_critical(self.ui, "Error", message)

    def _delete_clip_folder_now(self, clip_path: str) -> None:
        """Release media, purge cache, remove the folder and forget per-clip state."""
        # Unload + kill sniper/thumbs first — Windows won't delete held .m4s.
        if hasattr(self, "release_media_before_delete"):
            self.release_media_before_delete(clip_path)

        try:
            from steempeg.infra.media_cache import purge_clip_media_cache

            purge_clip_media_cache(getattr(self, "cache_dir", None), clip_path)
        except Exception:
            logging.exception("Clip media-cache purge failed")

        self._rmtree_clip_folder(clip_path)
        logging.info(f"Deleted clip folder: {clip_path}")
        if hasattr(self, "_on_queue_source_removed"):
            self._on_queue_source_removed(clip_path)
        norm = os.path.normpath(clip_path)
        if hasattr(self, "_clear_salvage_verified"):
            self._clear_salvage_verified(clip_path)
        if hasattr(self.ui, "table_clips"):
            for row in range(self.ui.table_clips.rowCount()):
                item = self.ui.table_clips.item(row, 0)
                if item and item.data(Qt.UserRole) and os.path.normpath(item.data(Qt.UserRole)) == norm:
                    item.setData(_CLIP_CURED_ROLE, False)
                    break
        salvaged = getattr(self, "_salvaged_clips", {})
        if norm in salvaged:
            del salvaged[norm]

    def _visible_grid_card(self, grid, item):
        if item is None or item.isHidden():
            return None
        card = grid.itemWidget(item)
        if card is None or not card.isVisible() or card.visibleRegion().isEmpty():
            return None
        return card

    def run_filter_with_card_fade(self, apply_grid) -> None:
        """Fade out grid cards the table just hid, run *apply_grid*, then fade in newcomers."""
        grid = getattr(self, "grid_clips", None)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if grid is None or table is None or not grid.isVisible():
            apply_grid()
            return
        hidden_now = set()
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            path = item.data(Qt.UserRole) if item is not None else None
            if path and table.isRowHidden(row):
                hidden_now.add(os.path.normcase(os.path.normpath(str(path))))
        before_visible = set()
        leaving = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            path = str(item.data(Qt.UserRole + 1) or "")
            if not path:
                continue
            key = os.path.normcase(os.path.normpath(path))
            before_visible.add(key)
            if key in hidden_now:
                leaving.append(path)

        def _then() -> None:
            apply_grid()
            QTimer.singleShot(0, lambda: self._fade_in_clip_cards(before_visible))

        if leaving:
            self._fade_out_clip_cards(leaving, _then, restore=True)
        else:
            _then()

    def _fade_in_clip_cards(self, skip_keys) -> None:
        grid = getattr(self, "grid_clips", None)
        if grid is None or not grid.isVisible():
            return
        for i in range(grid.count()):
            item = grid.item(i)
            card = self._visible_grid_card(grid, item)
            if card is None or card.graphicsEffect() is not None:
                continue
            path = str(item.data(Qt.UserRole + 1) or "")
            if not path or os.path.normcase(os.path.normpath(path)) in skip_keys:
                continue
            effect = QGraphicsOpacityEffect(card)
            effect.setOpacity(0.0)
            card.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", card)
            anim.setDuration(_CLIP_CARD_FADE_IN_MS)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(lambda c=card: self._clear_card_fade(c))
            card._fade_in_anim = anim
            anim.start()

    def _fade_in_new_card(self, card, item) -> None:
        """Freshly printed on-screen cards appear in a short cascade instead of popping."""
        # Scan inserts arrive throughout the fade. Keep the first painted shelf
        # opaque while Full / Quick is still appending rows behind it.
        if getattr(self, "_clips_scan_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None or not grid.isVisible():
            return
        try:
            if not grid.viewport().rect().intersects(grid.visualItemRect(item)):
                return
        except RuntimeError:
            return
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        if getattr(self, "_clips_progressive_active", False):
            delay = 0 if scrolling else self._clip_card_cascade_delay_ms()
            card.reveal_card(delay)
            reveals = getattr(self, "_clips_revealing_thumbnails", None)
            if reveals is not None:
                reveals.add(card)
            return
        if scrolling:
            return
        delay = self._clip_card_cascade_delay_ms()

        effect = QGraphicsOpacityEffect(card)
        effect.setOpacity(0.0)
        card.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", card)
        anim.setDuration(_CLIP_CARD_FADE_IN_MS)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.finished.connect(lambda c=card: self._clear_card_fade(c))
        card._fade_in_anim = anim
        QTimer.singleShot(delay, anim, anim.start)

    def _clip_card_cascade_delay_ms(self) -> int:
        now = time.monotonic()
        last, count = getattr(self, "_card_fade_burst", (0.0, 0))
        count = count + 1 if now - last < _CLIP_CARD_CASCADE_WINDOW_S else 0
        self._card_fade_burst = (now, count)
        return min(count * _CLIP_CARD_CASCADE_STEP_MS, _CLIP_CARD_CASCADE_MAX_MS)

    @staticmethod
    def _clear_card_fade(card) -> None:
        try:
            card.setGraphicsEffect(None)
            card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
        except RuntimeError:
            pass

    def _fade_out_clip_cards(self, clip_paths, on_done, *, restore: bool = False) -> None:
        """Fade the on-screen grid ClipCards for *clip_paths*, then run *on_done* once.

        Cards that aren't visible (List view, filtered, scrolled away, not
        materialized yet) are skipped; with none visible *on_done* runs right away.
        ``restore`` clears the fade after *on_done* — for cards that are only
        hidden (filter) and may come back.
        """
        grid = getattr(self, "grid_clips", None)
        cards = []
        if grid is not None and grid.isVisible():
            wanted = {os.path.normcase(os.path.normpath(p)) for p in clip_paths}
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None or item.isHidden():
                    continue
                path = str(item.data(Qt.UserRole + 1) or "")
                if path and os.path.normcase(os.path.normpath(path)) in wanted:
                    card = self._visible_grid_card(grid, item)
                    if card is not None:
                        cards.append(card)
        if not cards:
            on_done()
            return
        pending = [len(cards)]

        def _one_done() -> None:
            pending[0] -= 1
            if pending[0] == 0:
                on_done()
                if restore:
                    for card in cards:
                        self._clear_card_fade(card)

        for card in cards:
            card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            effect = QGraphicsOpacityEffect(card)
            card.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity", card)
            anim.setDuration(_CLIP_CARD_FADE_OUT_MS)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.finished.connect(_one_done)
            card._fade_out_anim = anim
            anim.start()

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
            # New Steam folders: Full scan (same as Choose/Add folder).
            self.scan_clips(announce_duplicates=True, fast=False)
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
        # First / primary folder: Full scan (ffprobe + Steam meta).
        self.scan_clips(announce_duplicates=True, fast=False)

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
        # New folder: Full scan so health + icons land once.
        self.scan_clips(announce_duplicates=True, fast=False)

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
        self.scan_clips(announce_duplicates=True, fast=False)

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

    def fast_sync_grid(self):
        """ INSTANT GRID SYNCHRONIZATION """
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'): return

        grid = self.grid_clips
        table = self.ui.table_clips

        grid.setUpdatesEnabled(False)
        grid.blockSignals(True)

        # 1. Create a dictionary for quick lookup clip_path -> row_index in the table
        table_order = {}
        for row in range(table.rowCount()):
            t_item = table.item(row, 0)
            if t_item:
                clip_path = t_item.data(Qt.UserRole)
                if clip_path:
                    key = os.path.normcase(os.path.normpath(str(clip_path)))
                    # Saving the index and visibility status
                    table_order[key] = {'row': row, 'hidden': table.isRowHidden(row)}

        # 2. Gently update grid elements
        for i in range(grid.count()):
            item = grid.item(i)
            clip_path = item.data(Qt.UserRole + 1)
            hidden = True
            key = (
                os.path.normcase(os.path.normpath(str(clip_path)))
                if clip_path
                else ""
            )
            if key and key in table_order:
                info = table_order[key]
                # Sort key only — never visible. (Opacity-dimmed cards used to show
                # this as a ghost "000084" in the thumb area.)
                item.setText(f"{info['row']:06d}")
                item.setForeground(QBrush(QColor(0, 0, 0, 0)))
                item.setData(Qt.UserRole, info['row'])
                hidden = info['hidden']
            item.setHidden(hidden)
        # 3. Qt's built-in ultra-fast sort
        grid.sortItems(Qt.AscendingOrder)
        # Drop the sort-key text so it cannot bleed through translucent cards.
        for i in range(grid.count()):
            item = grid.item(i)
            if item is not None:
                item.setText("")

        grid.blockSignals(False)
        grid.setUpdatesEnabled(True)
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        if hasattr(self, "sync_clip_card_edge_roles"):
            QTimer.singleShot(0, self.sync_clip_card_edge_roles)
        # Progressive only attaches ClipCards for the viewport. sortItems moves
        # placeholders into view without a scroll event — rematerialize once or
        # the first screen stays blank. Do not stack schedule+50ms+warm (startup storm).
        if getattr(self, "_clips_progressive_active", False):
            if getattr(self, "_startup_settle_active", False):
                # Cold-start: wait past the settle veil, then one viewport fill.
                QTimer.singleShot(400, self._clips_refresh_viewport)
            else:
                QTimer.singleShot(0, self._clips_refresh_viewport)

    def _library_filter_row_matches(self, row: int, saved: dict) -> bool:
        """Whether table row ``row`` should stay visible under ``saved_filter_state``."""
        from steempeg.ui.library.filters import (
            FilterMenu,
            _library_root_for_clip,
            _row_display_health_level,
        )

        table = self.ui.table_clips
        item_game = table.item(row, 0)
        item_type = table.item(row, 1)
        item_date = table.item(row, 2)
        item_dur = table.item(row, 3)

        selected_games = set(saved.get("games") or [])
        selected_types = set(saved.get("types") or [])
        selected_health = set(saved.get("health") or [])
        selected_folders = list(saved.get("folders") or [])
        roots = list(getattr(self, "clips_folders", None) or [])

        if saved.get("match_none"):
            return False

        # Active filter with an explicit empty games list = match nothing.
        if "games" in saved and not selected_games:
            return False

        if selected_games and item_game and item_game.text().strip() not in selected_games:
            return False
        if selected_types and item_type and item_type.text().strip() not in selected_types:
            return False
        if selected_health and item_game:
            if _row_display_health_level(item_game) not in selected_health:
                return False
        if selected_folders and item_game:
            clip_path = item_game.data(Qt.UserRole) or ""
            root = _library_root_for_clip(clip_path, roots)
            folder_keys = {
                os.path.normcase(os.path.normpath(p)) for p in selected_folders if p
            }
            if root is None or os.path.normcase(os.path.normpath(root)) not in folder_keys:
                return False
        if "tags" in saved and saved.get("tags") is not None and item_game:
            tag_store = getattr(self, "tag_store", None)
            if tag_store is not None:
                clip_path = item_game.data(Qt.UserRole) or ""
                if not tag_store.item_matches_tag_filter(
                    "clips", clip_path, set(saved.get("tags") or [])
                ):
                    return False
        if not self._clip_row_matches_search(row):
            return False

        min_date = saved.get("min_date")
        max_date = saved.get("max_date")
        min_time = saved.get("min_time")
        max_time = saved.get("max_time")
        min_dur_t = saved.get("min_dur")
        max_dur_t = saved.get("max_dur")
        min_time_sec = FilterMenu._qtime_to_sec(min_time) if min_time is not None else 0
        max_time_sec = (
            FilterMenu._qtime_to_sec(max_time) if max_time is not None else 24 * 3600 - 1
        )
        min_dur = FilterMenu._qtime_to_sec(min_dur_t) if min_dur_t is not None else 0
        max_dur = FilterMenu._qtime_to_sec(max_dur_t) if max_dur_t is not None else 0
        skip_duration = max_dur <= 0 and min_dur <= 0

        if item_date is not None:
            q_dt = FilterMenu._parse_row_datetime(item_date.text())
            if q_dt is not None:
                r_date = q_dt.date()
                if min_date is not None and hasattr(min_date, "isValid") and min_date.isValid():
                    if r_date < min_date:
                        return False
                if max_date is not None and hasattr(max_date, "isValid") and max_date.isValid():
                    if r_date > max_date:
                        return False
                r_time = (
                    q_dt.time().hour() * 3600
                    + q_dt.time().minute() * 60
                    + q_dt.time().second()
                )
                if r_time < min_time_sec or r_time > max_time_sec:
                    return False

        if item_dur is not None and not skip_duration:
            # Progressive shallow rows keep ``--:--`` until MPD backfill — do not
            # treat unknown duration as 0s (that hid whole games and made Apply
            # look broken when unchecking pills).
            dur_text = (item_dur.text() or "").strip()
            if dur_text and dur_text not in ("--:--", "—", "--"):
                r_dur = FilterMenu._parse_row_duration(dur_text)
                if r_dur < min_dur or r_dur > max_dur:
                    return False
        return True

    def reapply_saved_library_filters(self, *, scroll_top: bool = False) -> None:
        """Push ``saved_filter_state`` onto table + grid (or show everything).

        Fixes the portable desync where the filter popup looks cleared (no saved
        active state / defaults) while rows stay hidden from an earlier Apply —
        ghost cards and a blank strip you can still click.

        Always re-runs the current Sorting combo (Default, etc.) so Clear does
        not leave Progressive/discover order with the old filter block first.
        """
        if not hasattr(self.ui, "table_clips"):
            return
        table = self.ui.table_clips
        self._heal_stale_saved_library_filters()
        saved = getattr(self, "saved_filter_state", None)
        active = bool(saved and saved.get("active"))
        search_q = self._search_query_for_scope("clips")

        table.setUpdatesEnabled(False)
        try:
            if not active and not search_q:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, False)
            elif not active and search_q:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, not self._clip_row_matches_search(row, search_q))
            elif saved.get("match_none"):
                for row in range(table.rowCount()):
                    table.setRowHidden(row, True)
            else:
                for row in range(table.rowCount()):
                    table.setRowHidden(row, not self._library_filter_row_matches(row, saved))
                # Do not force-show selected / preview / queue rows that fall
                # outside the filter — filtered-out stays filtered-out.
        finally:
            table.setUpdatesEnabled(True)

        # Full-shelf sort — visibility alone left Progressive insert order, so
        # Clear looked like «old filter cards, then everyone else».
        self._restore_library_after_filter_change(scroll_top=scroll_top)
        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "sync_filter_pill_badge"):
            self.sync_filter_pill_badge()
        # A filter can reveal FG rows whose duration backfill was skipped while
        # they were outside the live viewport. Queue one visible-only pass after
        # the grid settles so their card footers receive the duration.
        QTimer.singleShot(0, lambda: self._schedule_clip_duration_backfill(live_only=True))

    def _sync_progressive_grid_filter_visibility(self) -> None:
        """Sync Progressive grid item hidden flags from the table (by clip path).

        Only ``QListWidgetItem.setHidden`` — never ``card.setVisible``. Forcing
        ``setVisible(False)`` on ClipCards while filtering left widgets invisible
        after Clear (item unhidden, widget still hidden) so the old filter block
        stayed painted on top and the rest of the shelf looked bolted on.
        """
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if grid is None or table is None:
            return
        hidden_by_path: dict[str, bool] = {}
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if not path:
                continue
            key = os.path.normcase(os.path.normpath(str(path)))
            hidden_by_path[key] = bool(table.isRowHidden(row))
        for i in range(grid.count()):
            gitem = grid.item(i)
            if gitem is None:
                continue
            path = str(gitem.data(Qt.UserRole + 1) or "")
            key = os.path.normcase(os.path.normpath(path)) if path else ""
            hidden = hidden_by_path.get(key, True)
            gitem.setHidden(hidden)
            # Repair any card left invisible by older setVisible(False) abuse.
            card = grid.itemWidget(gitem)
            if card is not None:
                try:
                    if card.isHidden() or not card.isVisibleTo(grid):
                        card.setVisible(True)
                except RuntimeError:
                    pass
        posters = getattr(self, "_progressive_clip_posters", None)
        if posters is not None:
            posters.retain_paths({path for path, hidden in hidden_by_path.items() if not hidden})

    def _restore_library_after_filter_change(self, *, scroll_top: bool = False) -> None:
        """Unhide/hide already applied on the table — re-assert Sorting + grid order.

        Clear/Apply must end in current combo order (Default = Steam stamp newest
        first), not Progressive discover order with the previous filter slice first.
        """
        if hasattr(self, "apply_sorting"):
            self.apply_sorting()
        else:
            if hasattr(self, "fast_sync_grid"):
                self.fast_sync_grid()
            if hasattr(self, "_sync_progressive_grid_filter_visibility"):
                self._sync_progressive_grid_filter_visibility()
        if scroll_top:
            grid = getattr(self, "grid_clips", None)
            if grid is not None:
                try:
                    bar = grid.verticalScrollBar()
                    if bar is not None:
                        bar.setValue(0)
                except RuntimeError:
                    pass
                try:
                    grid.doItemsLayout()
                except Exception:
                    pass
            # New top of shelf after Clear — fill viewport cards under Default order.
            if getattr(self, "_clips_progressive_active", False):
                QTimer.singleShot(0, self._clips_refresh_viewport)

    def _count_active_clips_filter_categories(self) -> int:
        """How many Clips filter *categories* are narrowed (not match count)."""
        from steempeg.ui.library.filters import (
            FilterMenu,
            _library_root_for_clip,
            _row_display_health_level,
        )

        saved = getattr(self, "saved_filter_state", None)
        if not saved or not saved.get("active"):
            return 0
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None or table.rowCount() <= 0:
            return 0

        all_games: set[str] = set()
        all_types: set[str] = set()
        all_health: set[str] = set()
        all_folders: set[str] = set()
        roots = list(getattr(self, "clips_folders", None) or [])
        min_dt = None
        max_dt = None
        min_sec = None
        max_sec = None
        for row in range(table.rowCount()):
            g = table.item(row, 0)
            t = table.item(row, 1)
            d = table.item(row, 2)
            dur = table.item(row, 3)
            if g is not None:
                name = g.text().strip()
                if name:
                    all_games.add(name)
                all_health.add(_row_display_health_level(g))
                clip_path = g.data(Qt.UserRole) or ""
                root = _library_root_for_clip(clip_path, roots)
                if root:
                    all_folders.add(os.path.normcase(os.path.normpath(root)))
            if t is not None:
                tl = t.text().strip()
                if tl:
                    all_types.add(tl)
            if d is not None:
                q_dt = FilterMenu._parse_row_datetime(d.text())
                if q_dt is not None:
                    if min_dt is None or q_dt < min_dt:
                        min_dt = q_dt
                    if max_dt is None or q_dt > max_dt:
                        max_dt = q_dt
            if dur is not None:
                sec = FilterMenu._parse_row_duration(dur.text())
                if min_sec is None or sec < min_sec:
                    min_sec = sec
                if max_sec is None or sec > max_sec:
                    max_sec = sec

        n = 0
        sel_games = {str(x).strip() for x in (saved.get("games") or []) if str(x).strip()}
        if "games" in saved and all_games and sel_games != all_games:
            n += 1
        sel_types = {str(x).strip() for x in (saved.get("types") or []) if str(x).strip()}
        if "types" in saved and all_types and sel_types != all_types:
            n += 1
        sel_health = {str(x).strip() for x in (saved.get("health") or []) if str(x).strip()}
        if "health" in saved and all_health and sel_health != all_health:
            n += 1
        sel_folders = {
            os.path.normcase(os.path.normpath(p))
            for p in (saved.get("folders") or [])
            if p
        }
        if "folders" in saved and all_folders and sel_folders != all_folders:
            n += 1
        has_tag_constraint = "tags" in saved and saved.get("tags") is not None
        tags_full = True
        if has_tag_constraint:
            from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

            store = getattr(self, "tag_store", None)
            all_tag_keys = (
                {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
                if store is not None
                else set()
            )
            sel_tags = set(saved.get("tags") or [])
            if all_tag_keys and sel_tags != all_tag_keys:
                n += 1
                tags_full = False

        min_date = saved.get("min_date")
        max_date = saved.get("max_date")
        if min_dt is not None and max_dt is not None:
            lib_min_d = min_dt.date()
            lib_max_d = max_dt.date()
            if (
                min_date is not None
                and hasattr(min_date, "isValid")
                and min_date.isValid()
                and min_date > lib_min_d
            ):
                n += 1
            elif (
                max_date is not None
                and hasattr(max_date, "isValid")
                and max_date.isValid()
                and max_date < lib_max_d
            ):
                n += 1

        min_time = saved.get("min_time")
        max_time = saved.get("max_time")
        min_t = FilterMenu._qtime_to_sec(min_time) if min_time is not None else 0
        max_t = (
            FilterMenu._qtime_to_sec(max_time) if max_time is not None else 24 * 3600 - 1
        )
        if min_t > 0 or max_t < 24 * 3600 - 1:
            n += 1

        min_dur_t = saved.get("min_dur")
        max_dur_t = saved.get("max_dur")
        min_dur = FilterMenu._qtime_to_sec(min_dur_t) if min_dur_t is not None else 0
        max_dur = FilterMenu._qtime_to_sec(max_dur_t) if max_dur_t is not None else 0
        if not (max_dur <= 0 and min_dur <= 0) and min_sec is not None and max_sec is not None:
            if min_dur > int(min_sec) or (max_dur > 0 and max_dur < int(max_sec)):
                n += 1

        # All chips fully selected and every row still matches bounds → ghost badge
        # (leftover date/duration snap after match-none). Treat as inactive.
        chips_full = (
            ("games" not in saved or not all_games or sel_games == all_games)
            and ("types" not in saved or not all_types or sel_types == all_types)
            and ("health" not in saved or not all_health or sel_health == all_health)
            and ("folders" not in saved or not all_folders or sel_folders == all_folders)
            and tags_full
        )
        if chips_full and n > 0 and table.rowCount() > 0:
            any_excluded = False
            for row in range(table.rowCount()):
                if not self._library_filter_row_matches(row, saved):
                    any_excluded = True
                    break
            if not any_excluded:
                return 0
        return n

    def _count_active_rendered_filter_categories(self) -> int:
        n = 0
        if getattr(self, "_rendered_filter_games", None) is not None:
            n += 1
        if getattr(self, "_rendered_filter_types", None) is not None:
            n += 1
        if getattr(self, "_rendered_filter_tags", None) is not None:
            n += 1
        return n

    def _count_active_screenshots_filter_categories(self) -> int:
        n = 0
        if getattr(self, "_screenshots_filter_games", None) is not None:
            n += 1
        if getattr(self, "_screenshots_filter_folders", None) is not None:
            n += 1
        if getattr(self, "_screenshots_filter_tags", None) is not None:
            n += 1
        return n

    def sync_filter_pill_badge(self) -> None:
        """Corner count on the funnel = active filter categories for the open tab."""
        pill = getattr(self, "btn_filter_pill", None)
        if pill is not None and hasattr(pill, "set_active_count"):
            mode = getattr(self, "_library_panel_mode", "clips")
            if mode == "rendered":
                count = self._count_active_rendered_filter_categories()
            elif mode == "screenshots":
                count = self._count_active_screenshots_filter_categories()
            else:
                count = self._count_active_clips_filter_categories()
            try:
                pill.set_active_count(count)
            except RuntimeError:
                pass
        self.sync_tags_pill_badge()
        self.sync_search_pill_state()

    def _ensure_library_search_queries(self) -> dict[str, str]:
        queries = getattr(self, "_library_search_queries", None)
        if not isinstance(queries, dict):
            queries = {"clips": "", "rendered": "", "screenshots": ""}
            self._library_search_queries = queries
        return queries

    def _search_query_for_scope(self, scope: str | None = None) -> str:
        key = scope if scope in ("clips", "rendered", "screenshots") else self._current_tag_scope()
        return str(self._ensure_library_search_queries().get(key) or "").strip()

    def item_note_text(self, scope: str, path: str) -> str:
        """Return stored note text for one item in ``scope``."""
        store = getattr(self, "tag_store", None)
        if store is None or not path:
            return ""
        try:
            return store.note_for_item(scope, path)
        except Exception:
            return ""

    def _clip_row_matches_search(self, row: int, query: str | None = None) -> bool:
        q = self._search_query_for_scope("clips") if query is None else str(query or "").strip()
        if not q:
            return True
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return True
        item_game = table.item(row, 0)
        if item_game is None:
            return False
        title = item_game.text().strip()
        clip_path = str(item_game.data(Qt.ItemDataRole.UserRole) or "")
        basename = os.path.basename(clip_path) if clip_path else ""
        store = getattr(self, "tag_store", None)
        if store is not None:
            return store.item_matches_search(
                "clips",
                clip_path,
                q,
                title=title,
                extra_texts=[basename] if basename else (),
            )
        low_q = q.casefold()
        return low_q in title.casefold() or low_q in basename.casefold()

    def sync_search_pill_state(self) -> None:
        """Highlight the Search pill whenever the open library tab has a query."""
        pill = getattr(self, "btn_search_pill", None)
        if pill is None or not hasattr(pill, "set_search_active"):
            return
        q = self._search_query_for_scope(self._current_tag_scope())
        try:
            pill.set_search_active(bool(q), q)
        except RuntimeError:
            pass

    def _scope_match_counts(self, scope: str) -> tuple[int, int]:
        if scope == "rendered":
            table = getattr(self, "table_rendered", None)
            if table is None:
                return (0, 0)
            total = table.rowCount()
            visible = sum(1 for r in range(total) if not table.isRowHidden(r))
            return (visible, total)
        if scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return (0, 0)
            total = grid.count()
            visible = sum(
                1 for i in range(total) if grid.item(i) is not None and not grid.item(i).isHidden()
            )
            return (visible, total)
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return (0, 0)
        total = table.rowCount()
        visible = sum(1 for r in range(total) if not table.isRowHidden(r))
        return (visible, total)

    def _position_search_menu(self) -> None:
        menu = getattr(self, "search_menu", None)
        anchor = (
            getattr(self, "btn_search_pill", None)
            or getattr(self, "btn_tags_pill", None)
            or getattr(self, "btn_filter_pill", None)
        )
        if menu is None or anchor is None:
            return
        bottom_left = anchor.mapToGlobal(QPoint(0, anchor.height()))
        x_shift = menu.width() - anchor.width()
        menu_y = bottom_left.y() + 5
        menu_x = bottom_left.x() - x_shift + 10
        from PySide6.QtGui import QGuiApplication

        screen = QGuiApplication.screenAt(bottom_left) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            menu_x = max(avail.left() + 4, min(menu_x, avail.right() - menu.width() - 4))
            if menu_y + menu.height() > avail.bottom() - 4:
                menu_y = max(avail.top() + 4, bottom_left.y() - anchor.height() - menu.height() - 5)
        menu.move(menu_x, menu_y)

    def _on_search_query_changed(self, text: str) -> None:
        scope = self._current_tag_scope()
        queries = self._ensure_library_search_queries()
        new_q = str(text or "")
        if queries.get(scope, "") == new_q:
            matched, total = self._scope_match_counts(scope)
            menu = getattr(self, "search_menu", None)
            if menu is not None:
                menu.update_match_count(scope, matched, total)
            self.sync_search_pill_state()
            return
        queries[scope] = new_q
        if scope == "rendered":
            if hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
        elif scope == "screenshots":
            if hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
        else:
            if hasattr(self, "run_filter_with_card_fade"):
                self.run_filter_with_card_fade(
                    lambda: self.reapply_saved_library_filters(scroll_top=True)
                )
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=True)
        matched, total = self._scope_match_counts(scope)
        menu = getattr(self, "search_menu", None)
        if menu is not None:
            menu.update_match_count(scope, matched, total)
        self.sync_search_pill_state()

    def _on_library_search_shortcut(self) -> None:
        if getattr(self, "is_fullscreen", False):
            return
        btn = getattr(self, "btn_search_pill", None)
        if btn is None or not btn.isVisible():
            return
        self.show_search_menu()

    def show_search_menu(self) -> None:
        from steempeg.ui.library.search_menu import LibrarySearchPopup

        if (
            not hasattr(self, "btn_search_pill")
            and not hasattr(self, "btn_tags_pill")
            and not hasattr(self, "btn_filter_pill")
        ):
            return
        menu = getattr(self, "search_menu", None)
        if menu is None:
            menu = LibrarySearchPopup(self.ui)
            menu.query_changed.connect(self._on_search_query_changed)
            self.search_menu = menu
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        scope = self._current_tag_scope()
        query = self._ensure_library_search_queries().get(scope, "")
        matched, total = self._scope_match_counts(scope)
        menu.set_scope_state(scope, query, matched, total)
        self._position_search_menu()
        pill = getattr(self, "btn_search_pill", None)
        if pill is not None and hasattr(pill, "track_filter_popup"):
            pill.track_filter_popup(menu)
        menu.show()
        menu.input_search.setFocus()
        menu.input_search.selectAll()
        QTimer.singleShot(0, self._position_search_menu)

    def _refresh_cards_notes_for_scope(self, scope: str, paths=None) -> None:
        from steempeg.core.library_tags import normalize_tag_item_key

        filter_keys = (
            {normalize_tag_item_key(scope, p) for p in paths if p}
            if paths is not None
            else None
        )
        if scope == "rendered":
            grid = getattr(self, "grid_rendered", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                card.set_note(self.item_note_text("rendered", fpath))
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return
            from steempeg.ui.library.screenshot_photo import ScreenshotPhoto

            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                photo = grid.itemWidget(item)
                if not isinstance(photo, ScreenshotPhoto):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                photo.set_note(self.item_note_text("screenshots", fpath))
        else:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                clip_path = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not clip_path:
                    table = getattr(getattr(self, "ui", None), "table_clips", None)
                    row = item.data(Qt.ItemDataRole.UserRole)
                    if table is not None and isinstance(row, int):
                        cell = table.item(row, 0)
                        if cell is not None:
                            clip_path = str(cell.data(Qt.ItemDataRole.UserRole) or "")
                if not clip_path:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, clip_path) not in filter_keys:
                    continue
                card.set_note(self.item_note_text("clips", clip_path))

    def _populate_note_menu_action(self, menu, scope: str, item_paths: list[str]) -> None:
        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        paths = list(item_paths)
        has_existing = len(paths) == 1 and store.has_note(scope, paths[0])
        label = "📝 Edit Note…" if has_existing else "📝 Add Note…"
        action = menu.addAction(label)
        action.triggered.connect(
            lambda _c=False, sc=scope, ps=paths: QTimer.singleShot(
                0, lambda: self.show_note_editor(sc, ps)
            )
        )

    def show_note_editor(self, scope: str, item_paths: list[str]) -> None:
        from PySide6.QtGui import QCursor, QGuiApplication
        from steempeg.ui.library.note_menu import NoteEditorPopup

        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        paths = [str(p) for p in item_paths if p]
        if not paths:
            return
        notes = [store.note_for_item(scope, p) for p in paths]
        initial = notes[0] if len(set(notes)) == 1 else ""
        title = os.path.basename(paths[0].rstrip("\\/")) if len(paths) == 1 else ""

        menu = getattr(self, "note_menu", None)
        if menu is None:
            parent = getattr(self, "ui", None)
            menu = NoteEditorPopup(parent)
            self.note_menu = menu
        try:
            menu.note_saved.disconnect()
        except (TypeError, RuntimeError):
            pass

        def _commit_note(text: str, sc: str = scope, ps: list[str] = paths) -> None:
            store.set_note_on_items(sc, ps, text)
            self._refresh_cards_notes_for_scope(sc, ps)
            if self._search_query_for_scope(sc):
                if sc == "rendered" and hasattr(self, "_apply_rendered_filters"):
                    self._apply_rendered_filters()
                elif sc == "screenshots" and hasattr(self, "_apply_screenshots_filters"):
                    self._apply_screenshots_filters()
                elif hasattr(self, "reapply_saved_library_filters"):
                    self.reapply_saved_library_filters(scroll_top=False)

        menu.note_saved.connect(_commit_note)
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        menu.open_for(title, initial, item_count=len(paths))

        cursor_pos = QCursor.pos()
        x = cursor_pos.x() - menu.width() // 2
        y = cursor_pos.y() + 8
        screen = QGuiApplication.screenAt(cursor_pos) or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            x = max(avail.left() + 6, min(x, avail.right() - menu.width() - 6))
            y = max(avail.top() + 6, min(y, avail.bottom() - menu.height() - 6))
        menu.move(x, y)
        menu.show()
        menu.editor.setFocus()

    def item_tag_badges(self, scope: str, path: str) -> list[tuple[str, str]]:
        """Return ``[(name, hex_color), ...]`` badges for a library item."""
        store = getattr(self, "tag_store", None)
        if store is None or not path:
            return []
        try:
            return store.tag_badges_for_item(scope, path)
        except Exception:
            return []

    def _current_tag_scope(self) -> str:
        mode = getattr(self, "_library_panel_mode", "clips")
        if mode in ("rendered", "screenshots"):
            return mode
        return "clips"

    def _active_tag_filter_for_scope(self, scope: str) -> set[str] | None:
        if scope == "rendered":
            val = getattr(self, "_rendered_filter_tags", None)
            return set(val) if val is not None else None
        if scope == "screenshots":
            val = getattr(self, "_screenshots_filter_tags", None)
            return set(val) if val is not None else None
        saved = getattr(self, "saved_filter_state", None)
        if isinstance(saved, dict) and saved.get("active") and "tags" in saved:
            raw = saved.get("tags")
            return set(raw) if raw is not None else None
        return None

    def _item_paths_for_scope(self, scope: str) -> list[str]:
        paths: list[str] = []
        if scope == "rendered":
            table = getattr(self, "table_rendered", None)
            if table is not None:
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is not None:
                for i in range(grid.count()):
                    item = grid.item(i)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        else:
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            if table is not None:
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        p = str(item.data(Qt.ItemDataRole.UserRole) or "")
                        if p:
                            paths.append(p)
        return paths

    def sync_tags_pill_badge(self) -> None:
        """Corner badge on Tags pill = number of actively filtered tags on open tab."""
        pill = getattr(self, "btn_tags_pill", None)
        if pill is None or not hasattr(pill, "set_active_count"):
            return
        scope = self._current_tag_scope()
        active = self._active_tag_filter_for_scope(scope)
        count = 0
        if active is not None:
            store = getattr(self, "tag_store", None)
            if store is not None:
                from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

                all_keys = {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
                if active != all_keys:
                    count = len(active)
            else:
                count = len(active)
        try:
            pill.set_active_count(count)
        except RuntimeError:
            pass

    def _set_tag_filter_for_scope(self, scope: str, tag_ids: set[str] | None) -> None:
        if scope == "rendered":
            self._rendered_filter_tags = set(tag_ids) if tag_ids is not None else None
            if hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
        elif scope == "screenshots":
            self._screenshots_filter_tags = set(tag_ids) if tag_ids is not None else None
            if hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
        else:
            saved = getattr(self, "saved_filter_state", None)
            if tag_ids is None:
                if isinstance(saved, dict):
                    updated = dict(saved)
                    updated.pop("tags", None)
                    other_keys = ("games", "types", "health", "folders")
                    has_other = any(k in updated for k in other_keys)
                    self.saved_filter_state = updated if has_other else None
            else:
                updated = dict(saved) if isinstance(saved, dict) else {}
                updated["active"] = True
                updated.pop("match_none", None)
                updated["tags"] = sorted(tag_ids)
                self.saved_filter_state = updated
            if hasattr(self, "run_filter_with_card_fade"):
                self.run_filter_with_card_fade(
                    lambda: self.reapply_saved_library_filters(scroll_top=False)
                )
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=False)
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()

    def _toggle_quick_tag_filter(self, tag_id: str) -> None:
        from PySide6.QtWidgets import QApplication as _QApp

        scope = self._current_tag_scope()
        current = self._active_tag_filter_for_scope(scope)
        ctrl = bool(_QApp.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier)
        if ctrl:
            new_set = set(current) if current is not None else set()
            if tag_id in new_set:
                new_set.discard(tag_id)
                target = new_set if new_set else None
            else:
                new_set.add(tag_id)
                target = new_set
        else:
            if current == {tag_id}:
                target = None
            else:
                target = {tag_id}
        self._set_tag_filter_for_scope(scope, target)

    def _clear_quick_tag_filter(self) -> None:
        self._set_tag_filter_for_scope(self._current_tag_scope(), None)

    def _refresh_cards_tags_for_scope(self, scope: str, paths=None) -> None:
        from steempeg.core.library_tags import normalize_tag_item_key

        filter_keys = (
            {normalize_tag_item_key(scope, p) for p in paths if p}
            if paths is not None
            else None
        )
        if scope == "rendered":
            grid = getattr(self, "grid_rendered", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                card.set_tags(self.item_tag_badges("rendered", fpath))
        elif scope == "screenshots":
            grid = getattr(self, "grid_screenshots", None)
            if grid is None:
                return
            from steempeg.ui.library.screenshot_photo import ScreenshotPhoto

            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                photo = grid.itemWidget(item)
                if not isinstance(photo, ScreenshotPhoto):
                    continue
                fpath = str(item.data(Qt.ItemDataRole.UserRole) or "")
                if not fpath:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, fpath) not in filter_keys:
                    continue
                photo.set_tags(self.item_tag_badges("screenshots", fpath))
        else:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                clip_path = str(item.data(Qt.ItemDataRole.UserRole + 1) or "")
                if not clip_path:
                    table = getattr(getattr(self, "ui", None), "table_clips", None)
                    row = item.data(Qt.ItemDataRole.UserRole)
                    if table is not None and isinstance(row, int):
                        cell = table.item(row, 0)
                        if cell is not None:
                            clip_path = str(cell.data(Qt.ItemDataRole.UserRole) or "")
                if not clip_path:
                    continue
                if filter_keys is not None and normalize_tag_item_key(scope, clip_path) not in filter_keys:
                    continue
                card.set_tags(self.item_tag_badges("clips", clip_path))

    def _prune_deleted_tag_filters(self) -> None:
        from steempeg.core.library_tags import UNTAGGED_FILTER_KEY

        store = getattr(self, "tag_store", None)
        if store is None:
            return
        valid_ids = {t.id for t in store.list_tags()} | {UNTAGGED_FILTER_KEY}
        for scope in ("rendered", "screenshots"):
            cur = self._active_tag_filter_for_scope(scope)
            if cur is not None:
                pruned = cur & valid_ids
                new_val = pruned if pruned else None
                if scope == "rendered" and new_val != cur:
                    self._rendered_filter_tags = new_val
                    if hasattr(self, "_apply_rendered_filters"):
                        self._apply_rendered_filters()
                elif scope == "screenshots" and new_val != cur:
                    self._screenshots_filter_tags = new_val
                    if hasattr(self, "_apply_screenshots_filters"):
                        self._apply_screenshots_filters()
        saved = getattr(self, "saved_filter_state", None)
        if isinstance(saved, dict) and "tags" in saved and saved.get("tags") is not None:
            cur = set(saved.get("tags") or [])
            pruned = cur & valid_ids
            if pruned != cur:
                self._set_tag_filter_for_scope("clips", pruned if pruned else None)

    def _on_library_tags_changed(self) -> None:
        self._prune_deleted_tag_filters()
        for scope in ("clips", "rendered", "screenshots"):
            self._refresh_cards_tags_for_scope(scope)
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()

    def toggle_tag_on_library_items(self, scope: str, paths: list[str], tag_id: str) -> None:
        store = getattr(self, "tag_store", None)
        if store is None or not paths:
            return
        store.toggle_tag_on_items(scope, paths, tag_id)
        self._refresh_cards_tags_for_scope(scope, paths)
        if self._active_tag_filter_for_scope(scope) is not None:
            if scope == "rendered" and hasattr(self, "_apply_rendered_filters"):
                self._apply_rendered_filters()
            elif scope == "screenshots" and hasattr(self, "_apply_screenshots_filters"):
                self._apply_screenshots_filters()
            elif hasattr(self, "reapply_saved_library_filters"):
                self.reapply_saved_library_filters(scroll_top=False)
        self.sync_filter_pill_badge()
        self._refresh_tags_menu_if_visible()

    def _populate_tags_submenu(self, menu, scope: str, item_paths: list[str]) -> None:
        from steempeg.ui.widgets.tags_pill_button import build_tag_dot_icon

        store = getattr(self, "tag_store", None)
        if store is None or not item_paths:
            return
        tags_menu = menu.addMenu("🏷️ Tags")
        tags_menu.setStyleSheet(menu.styleSheet())
        tags = store.list_tags()
        paths = list(item_paths)
        for tag in tags:
            state = store.selection_tag_state(scope, paths, tag.id)
            prefix = "✓ " if state == "all" else ("◐ " if state == "some" else "")
            action = tags_menu.addAction(
                build_tag_dot_icon(tag.color, 12),
                f"{prefix}{tag.name}".replace("&", "&&"),
            )
            action.triggered.connect(
                lambda _c=False, sc=scope, ps=paths, tid=tag.id: self.toggle_tag_on_library_items(
                    sc, ps, tid
                )
            )
        if tags:
            tags_menu.addSeparator()
        new_action = tags_menu.addAction("＋ New tag…")
        new_action.triggered.connect(
            lambda _c=False, sc=scope, ps=paths: QTimer.singleShot(
                0, lambda: self.show_tags_menu(pending_assign=(sc, ps))
            )
        )

    def _refresh_tags_menu_if_visible(self) -> None:
        menu = getattr(self, "tags_menu", None)
        if menu is None or not menu.isVisible():
            return
        scope = self._current_tag_scope()
        store = getattr(self, "tag_store", None)
        counts = (
            store.counts_for_scope(scope, self._item_paths_for_scope(scope))
            if store is not None
            else {}
        )
        menu.refresh(
            self,
            scope=scope,
            active_tag_ids=self._active_tag_filter_for_scope(scope),
            item_counts=counts,
        )
        self._position_tags_menu()

    def _position_tags_menu(self) -> None:
        menu = getattr(self, "tags_menu", None)
        anchor = getattr(self, "btn_tags_pill", None) or getattr(self, "btn_filter_pill", None)
        if menu is None or anchor is None:
            return
        bottom_left = anchor.mapToGlobal(QPoint(0, anchor.height()))
        x_shift = menu.width() - anchor.width()
        menu_y = bottom_left.y() + 5
        menu.move(bottom_left.x() - x_shift + 10, menu_y)
        floor_y = (
            self._filter_popup_floor_y(menu_y)
            if hasattr(self, "_filter_popup_floor_y")
            else menu_y + 420
        )
        menu.set_content_max_height(max(180, floor_y - menu_y - 8))

    def show_tags_menu(self, *, pending_assign: tuple[str, list[str]] | None = None) -> None:
        from steempeg.ui.library.tags_menu import TagsMenu

        if not hasattr(self, "btn_tags_pill") and not hasattr(self, "btn_filter_pill"):
            return
        menu = getattr(self, "tags_menu", None)
        if menu is None:
            menu = TagsMenu(self.ui)
            menu.tags_changed.connect(self._on_library_tags_changed)
            menu.tag_filter_toggled.connect(self._toggle_quick_tag_filter)
            menu.tag_filter_cleared.connect(self._clear_quick_tag_filter)
            self.tags_menu = menu
        scope = (
            pending_assign[0]
            if pending_assign and pending_assign[0] in ("clips", "rendered", "screenshots")
            else self._current_tag_scope()
        )
        store = getattr(self, "tag_store", None)
        counts = (
            store.counts_for_scope(scope, self._item_paths_for_scope(scope))
            if store is not None
            else {}
        )
        dense = (
            self._filter_menu_density()
            if hasattr(self, "_filter_menu_density")
            else getattr(self, "_ui_density", None)
        )
        if dense is not None:
            menu.apply_density(dense)
        menu.refresh(
            self,
            scope=scope,
            active_tag_ids=self._active_tag_filter_for_scope(scope),
            item_counts=counts,
            pending_assign=pending_assign,
        )
        self._position_tags_menu()
        pill = getattr(self, "btn_tags_pill", None)
        if pill is not None and hasattr(pill, "track_filter_popup"):
            pill.track_filter_popup(menu)
        menu.show()
        menu.input_new_tag.setFocus()
        QTimer.singleShot(0, self._position_tags_menu)

    def sync_library_filter_view(self) -> None:
        """Align grid visibility with remembered filters before showing the library."""
        self.reapply_saved_library_filters()

    def _reset_clips_filter_memory(self) -> None:
        """Drop remembered Clips filters (same wipe Refresh uses)."""
        self.saved_filter_state = None
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        if hasattr(self, "sync_filter_pill_badge"):
            self.sync_filter_pill_badge()
        menu = getattr(self, "filter_menu", None)
        if menu is not None:
            try:
                menu.deleteLater()
            except Exception:
                pass
            self.filter_menu = None

    def _heal_stale_saved_library_filters(self) -> bool:
        """Rewrite saved filters that cannot match the current library.

        After Clear list → add first folder, remembered Folders still point at the
        old roots — ``sync_library_filter_view`` then hides every new clip until
        the user hits Refresh (which wipes filters). Same when roots move.
        """
        saved = getattr(self, "saved_filter_state", None)
        if not isinstance(saved, dict) or not saved.get("active"):
            return False
        if saved.get("match_none"):
            return False

        changed = False
        saved = dict(saved)
        roots = [
            os.path.normpath(p)
            for p in (getattr(self, "clips_folders", None) or [])
            if p
        ]
        root_keys = {os.path.normcase(r) for r in roots}

        if "folders" in saved and roots:
            folders = [p for p in (saved.get("folders") or []) if p]
            # Drop roots that are no longer in the library list (remove folder).
            pruned = [
                p
                for p in folders
                if os.path.normcase(os.path.normpath(p)) in root_keys
            ]
            if pruned != folders:
                changed = True
                if pruned:
                    saved["folders"] = pruned
                else:
                    # Only pointed at removed roots — drop the Folders constraint.
                    del saved["folders"]
            elif folders and not (
                {os.path.normcase(os.path.normpath(p)) for p in folders} & root_keys
            ):
                # Non-empty stale list with zero overlap → accept all current roots.
                saved["folders"] = list(roots)
                changed = True

        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None and "games" in saved:
            selected = {str(g).strip() for g in (saved.get("games") or []) if g}
            if selected and table.rowCount() > 0:
                present: set[str] = set()
                for row in range(table.rowCount()):
                    item = table.item(row, 0)
                    if item is not None:
                        name = item.text().strip()
                        if name:
                            present.add(name)
                if present and not (selected & present):
                    saved["games"] = sorted(present)
                    changed = True

        if not changed:
            return False
        self.saved_filter_state = saved
        if hasattr(self, "_persist_library_filter_memory"):
            self._persist_library_filter_memory()
        return True

    # --- TRUE HIGH-END FULLSCREEN SYSTEM ---
    def refresh_library(self):
        """ Refresh button: wipe the active filter, deselect the current clip/queue job,
        reset the player + settings panel, then rescan the folder from scratch. """
        # 1. Drop the remembered filter so the menu reopens at defaults and nothing stays hidden
        self._reset_clips_filter_memory()

        # 2. Reset the selected clip, the player surface and every settings tab
        if hasattr(self, 'close_current_clip'):
            self.close_current_clip()

        # 3. Drop the queue selection (the queued jobs themselves are kept)
        if hasattr(self, "_clear_queue_selection"):
            self._clear_queue_selection()
        else:
            self._selected_queue_job_id = None
        if hasattr(self, "refresh_render_queue_panel"):
            self.refresh_render_queue_panel()

        # 4. Rescan folders. Progressive is launch-only — Refresh runs Full.
        self._stop_clip_poster_backfill()
        self._startup_refresh_steam_meta = True
        self.scan_clips(fast=False, lazy_cards=False)

    def _insert_scanned_clip_row(self, row: ScannedClip) -> int:
        """Append one scanned clip to the hidden table (+ grid card). Returns row index."""
        rows = getattr(self, "_library_clip_rows", None)
        if rows is None:
            rows = []
            self._library_clip_rows = rows
        rows.append(row)

        table = self.ui.table_clips
        row_position = table.rowCount()
        table.insertRow(row_position)

        # Local cache icons only — needed for filter pills. Never walk the Steam
        # library folder here (that was the Progressive UI hitch).
        icon = QIcon()
        if row.use_unknown_icon:
            from steempeg.infra.paths import get_resource_path

            unknown_icon = get_resource_path("unknown_icon.png")
            if os.path.isfile(unknown_icon):
                icon = QIcon(unknown_icon)
        elif row.app_id:
            icon = self.get_game_icon(row.app_id, allow_download=False)
            if icon.isNull() and row.icon_disk_path and os.path.isfile(
                row.icon_disk_path
            ):
                # icon_disk_path is under cache_dir when seeded from health/session.
                try:
                    cache_root = os.path.normcase(
                        os.path.normpath(getattr(self, "cache_dir", "") or "")
                    )
                    disk = os.path.normcase(os.path.normpath(row.icon_disk_path))
                    if cache_root and disk.startswith(cache_root):
                        icon = self._icon_from_disk(row.icon_disk_path, row.app_id)
                except OSError:
                    pass

        item_game = QTableWidgetItem(icon, row.game_name)
        item_game.setData(Qt.UserRole, row.full_path)
        if row.game_name.strip().lower() == "unknown":
            item_game.setToolTip(row.full_path)
        item_game.setData(_CLIP_HEALTH_ROLE, row.health_level)
        item_game.setData(_CLIP_HEALTH_ISSUES_ROLE, "\n".join(row.health_issues))
        self._sync_cured_role_on_item(item_game, row.full_path)
        table.setItem(row_position, 0, item_game)

        item_type = QTableWidgetItem(row.rec_type)
        item_type.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 1, item_type)

        item_date = QTableWidgetItem(row.date_display)
        item_date.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 2, item_date)

        item_duration = QTableWidgetItem(row.duration_str)
        item_duration.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
        table.setItem(row_position, 3, item_duration)

        self._append_grid_card_for_row(row_position)
        from steempeg.services.new_clip_trace import trace

        trace(row.full_path, "table-inserted", date=row.date_display,
              duration=row.duration_str, title=row.game_name)
        return row_position

    def _remove_library_clip_paths_from_ui(self, paths) -> int:
        """Drop listed clip folders from the table/grid/rows — disk untouched.

        Used when a better Steam session sibling appears (CLIP replaces FG/BG)
        or right after deleting clip folders, without rebuilding every ClipCard.
        Returns how many rows were removed.
        """
        norm_keys = {
            os.path.normcase(os.path.normpath(p)) for p in (paths or []) if p
        }
        if not norm_keys or not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return 0

        table = self.ui.table_clips
        rows_to_remove: list[int] = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if path and os.path.normcase(os.path.normpath(str(path))) in norm_keys:
                rows_to_remove.append(row)
        if not rows_to_remove:
            return 0

        rows = getattr(self, "_library_clip_rows", None)
        if rows is not None:
            self._library_clip_rows = [
                r
                for r in rows
                if os.path.normcase(os.path.normpath(r.full_path)) not in norm_keys
            ]

        table.setUpdatesEnabled(False)
        try:
            for row in reversed(rows_to_remove):
                table.removeRow(row)
        finally:
            table.setUpdatesEnabled(True)

        self._grid_anchor_item = None
        self._grid_anchor_index = -1
        live = getattr(self, "_clip_live_paths", None)
        if isinstance(live, set):
            live.difference_update(norm_keys)
        visual_selected = getattr(self, "_clips_visual_selected_rows", None)
        if isinstance(visual_selected, set):
            visual_selected.difference_update(norm_keys)

        grid = getattr(self, "grid_clips", None)
        if grid is not None:
            row_by_key: dict[str, int] = {}
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if item is None:
                    continue
                path = item.data(Qt.UserRole)
                if path:
                    row_by_key[os.path.normcase(os.path.normpath(str(path)))] = row

            grid.setUpdatesEnabled(False)
            was_blocked = grid.blockSignals(True)
            try:
                for i in range(grid.count() - 1, -1, -1):
                    gitem = grid.item(i)
                    if gitem is None:
                        continue
                    gpath = gitem.data(Qt.UserRole + 1)
                    gkey = (
                        os.path.normcase(os.path.normpath(str(gpath)))
                        if gpath
                        else ""
                    )
                    card = grid.itemWidget(gitem)
                    if gkey in norm_keys:
                        if card is not None:
                            grid.removeItemWidget(gitem)
                            card.deleteLater()
                        grid.takeItem(i)
                    elif gkey in row_by_key:
                        new_row = row_by_key[gkey]
                        gitem.setData(Qt.UserRole, new_row)
                        if card is not None and hasattr(card, "row_idx"):
                            card.row_idx = new_row
            finally:
                grid.blockSignals(was_blocked)
                grid.setUpdatesEnabled(True)

            if hasattr(self, "sync_clip_card_edge_roles"):
                QTimer.singleShot(0, self.sync_clip_card_edge_roles)
            if (
                getattr(self, "_clips_progressive_active", False)
                and hasattr(self, "_clips_refresh_viewport")
            ):
                QTimer.singleShot(0, self._clips_refresh_viewport)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        return len(rows_to_remove)

    def _purge_inferior_session_siblings(self) -> int:
        """Collapse clip_/bg_/fg_ duplicates already listed in the library UI."""
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return 0
        paths: list[str] = []
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is None:
                continue
            path = item.data(Qt.UserRole)
            if path:
                paths.append(str(path))
        dropped = session_duplicate_paths_to_drop(
            paths, preferred_roots=list(getattr(self, "clips_folders", None) or [])
        )
        if not dropped:
            return 0
        removed = self._remove_library_clip_paths_from_ui(dropped)
        if removed:
            logging.info(
                "Library: removed %d inferior Steam session sibling(s) (FG/BG under CLIP)",
                removed,
            )
            self._persist_clips_library_snapshot()
        return removed

    def _clip_card_footer_text(self, title: str, date_raw: str, duration: str) -> str:
        """Grid footer: ``date\\ntime • duration`` (omit empty / placeholder duration)."""
        if title.strip().lower() == "unknown":
            return "FG"
        lines = (date_raw or "").split("\n", 1)
        date_line = (lines[0] if lines else "").strip() or "Today"
        time_line = lines[1].strip() if len(lines) > 1 else ""
        dur = (duration or "").strip()
        if dur in ("--:--", "—", "--"):
            dur = ""
        if time_line and dur:
            return f"{date_line}\n{time_line} • {dur}"
        if time_line:
            return f"{date_line}\n{time_line}"
        if dur:
            return f"{date_line} • {dur}"
        return date_line

    def _append_grid_card_for_row(self, row: int) -> None:
        """Add one grid card for ``row`` without rebuilding the whole grid."""
        if not hasattr(self, "grid_clips") or not hasattr(self.ui, "table_clips"):
            return

        if (
            getattr(self, "_clips_scan_active", False)
            and getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_scan_append_new_only", False)
            and not getattr(self, "_publishing_scan_grid", False)
        ):
            deferred = getattr(self, "_scan_deferred_grid_rows", None)
            if deferred is not None or self._clips_first_screen_filled():
                if deferred is None:
                    deferred = []
                    self._scan_deferred_grid_rows = deferred
                deferred.append(row)
                return

        table = self.ui.table_clips
        title_item = table.item(row, 0)
        if not title_item:
            return
        clip_path = title_item.data(Qt.UserRole)

        item = QListWidgetItem(self.grid_clips)
        item.setSizeHint(_clips_card_cell_size(self))
        item.setData(Qt.UserRole, row)
        item.setData(Qt.UserRole + 1, clip_path)
        if table.isRowHidden(row):
            item.setHidden(True)

        if getattr(self, "_clips_progressive_active", False):
            # Materialize live quiet-appended clips right away (small batch),
            # keeping bulk scans / offline catch-up viewport-lazy.
            quiet_live = (
                bool(getattr(self, "_scan_append_new_only", False))
                and int(getattr(self, "_scan_inserted", 0) or 0) < 8
                and not table.isRowHidden(row)
            )
            if not quiet_live:
                # Placeholder only — ClipCard waits for viewport materialize.
                return
        self._attach_clip_card_to_grid_item(item)

    def _publish_deferred_scan_grid_rows(self) -> None:
        """Append off-screen scan placeholders once, keeping scan state intact."""
        rows = getattr(self, "_scan_deferred_grid_rows", None) or []
        self._scan_deferred_grid_rows = None
        self._publishing_scan_grid = True
        try:
            for row in rows:
                self._append_grid_card_for_row(row)
        finally:
            self._publishing_scan_grid = False

    def _table_row_for_grid_item(self, item) -> int:
        """Table row of the grid item's clip, matched by path (row ids go stale)."""
        table = self.ui.table_clips
        try:
            row = int(item.data(Qt.UserRole))
        except (TypeError, ValueError):
            row = -1
        key = self._grid_item_clip_key(item)
        if not key:
            return row if 0 <= row < table.rowCount() else -1
        if 0 <= row < table.rowCount():
            cell = table.item(row, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) == key:
                return row
        for r in range(table.rowCount()):
            cell = table.item(r, 0)
            if cell is not None and self._clip_key(cell.data(Qt.UserRole)) == key:
                item.setData(Qt.UserRole, r)
                return r
        return -1

    def _attach_clip_card_to_grid_item(self, item: QListWidgetItem) -> ClipCard | None:
        """Build / attach a ClipCard for an existing grid item (materialize path)."""
        if not hasattr(self, "grid_clips") or not hasattr(self.ui, "table_clips"):
            return None
        if item is None:
            return None
        existing = self.grid_clips.itemWidget(item)
        if isinstance(existing, ClipCard):
            return existing

        table = self.ui.table_clips
        row = self._table_row_for_grid_item(item)
        if row < 0:
            return None
        title_item = table.item(row, 0)
        date_item = table.item(row, 2)
        if not title_item:
            return None

        title = title_item.text() if title_item else "Unknown"
        date_raw = date_item.text() if date_item else "Today"
        time_item = table.item(row, 3)
        dur_str = time_item.text().strip() if time_item else ""
        footer_right = self._clip_card_footer_text(title.strip(), date_raw, dur_str)

        clip_path = title_item.data(Qt.UserRole) or item.data(Qt.UserRole + 1)
        health_color = None
        if title_item.data(_CLIP_CURED_ROLE):
            health_color = health.HEALTH_COLORS[health.ClipHealth.CURED]
        else:
            level = title_item.data(_CLIP_HEALTH_ROLE)
            if level:
                try:
                    health_color = health.HEALTH_COLORS[health.ClipHealth(level)]
                except ValueError:
                    health_color = health.HEALTH_COLORS[health.ClipHealth.DEAD]

        icon_path = ""
        thumb_path = ""
        thumb_image = None
        badge_text = "Clip"

        if clip_path:
            clip_folder_name = os.path.basename(str(clip_path))
            parts = clip_folder_name.split("_")

            if title.strip().lower() == "unknown":
                badge_text = "FG"
                from steempeg.infra.paths import get_resource_path

                unknown_icon = get_resource_path("unknown_icon.png")
                if os.path.isfile(unknown_icon):
                    icon_path = unknown_icon
            elif len(parts) > 0:
                prefix = parts[0].upper()
                if prefix in ["FG", "BG", "CLIP"]:
                    badge_text = prefix

            if not icon_path and len(parts) >= 2 and parts[1].isdigit():
                icon_path = games.game_icon_cache_path(self.cache_dir, parts[1])

            # Progressive / Skip: disk thumbs only — never ffmpeg-generate here.
            progressive = bool(getattr(self, "_clips_progressive_active", False))
            if getattr(self, "_scan_snapshot_restore", False):
                thumb_path = self._snapshot_local_poster_only(str(clip_path))
            elif progressive and not getattr(self, "_clips_eager_cards_pending", False):
                posters = self._clips_posters()
                key = self._clip_key(clip_path)
                thumb_image = posters.image(key)
                # The first shelf can display existing previews before ShowWindow.
                if thumb_image is None and not self.ui.isVisible():
                    thumb_image = read_progressive_poster(
                        resolve_clip_thumbnail_ui_safe(str(clip_path), self.cache_dir),
                        self.ui.devicePixelRatioF(),
                    )
                    posters.remember(key, thumb_image)
            elif getattr(self, "_clips_eager_cards_pending", False):
                thumb_path = resolve_clip_thumbnail_ui_safe(
                    str(clip_path), getattr(self, "cache_dir", None)
                )
            elif os.path.exists(str(clip_path)):
                thumb_path = resolve_clip_thumbnail(
                    str(clip_path), self.cache_dir, allow_generate=False
                )

        is_unknown_clip = title.strip().lower() == "unknown"
        item.setData(Qt.UserRole + 1, clip_path)

        queue_membership = None
        queue_mode = (
            not hasattr(self, "_queue_is_active") or bool(self._queue_is_active())
        )
        if clip_path and hasattr(self, "render_queue") and queue_mode:
            jobs = self.render_queue.find_all_by_clip_path(clip_path)
            if jobs:
                queue_membership = [
                    (int(j.queue_index), render_status_color(j.status, "#ffcc00"))
                    for j in jobs
                ]

        card = ClipCard(
            title.strip(),
            footer_right,
            badge_text,
            thumb_path,
            icon_path,
            row,
            health_color=health_color,
            round_icon=is_unknown_clip,
            on_left_click=lambda ev, grid_item=item: self._defer_grid_select_item(grid_item, ev),
            on_right_click=lambda ev, grid_item=item: self._handle_grid_card_context_menu(grid_item, ev),
            on_hover_preview_enter=(
                (lambda card, p=clip_path: self._card_hover_preview_controller().on_card_enter(card, p))
                if clip_path and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            on_hover_preview_leave=(
                (lambda card: self._card_hover_preview_controller().on_card_leave(card))
                if clip_path and hasattr(self, "_card_hover_preview_controller")
                else None
            ),
            card_size=getattr(self, "_clips_card_size", None),
            info_tip=f"{title.strip()}\n{footer_right}".strip(),
            thumb_image=thumb_image,
            tags=(
                self.item_tag_badges("clips", clip_path)
                if hasattr(self, "item_tag_badges")
                else ()
            ),
            note=(
                self.item_note_text("clips", clip_path)
                if hasattr(self, "item_note_text")
                else ""
            ),
        )
        from steempeg.services.new_clip_trace import trace

        trace(str(clip_path or ""), "card-created", date=date_raw, duration=dur_str,
              footer_input=footer_right, footer_label=card.date_lbl.text())
        if queue_membership:
            card.set_queue_badge(membership=queue_membership)
        is_dead = False
        if title_item is not None and not title_item.data(_CLIP_CURED_ROLE):
            level = title_item.data(_CLIP_HEALTH_ROLE)
            is_dead = level == health.ClipHealth.DEAD.value
        progressive_ready = (
            getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_clips_scan_active", False)
        )
        if (
            getattr(self, "_scan_snapshot_restore", False)
            and not getattr(self, "_clips_progressive_active", False)
        ) or progressive_ready:
            card.set_unavailable(dead=is_dead, no_preview=False)
        else:
            card.set_unavailable(dead=is_dead, no_preview=not card.has_thumbnail())
        # setItemWidget shows the card at its current pos — place it first, or every
        # idle-fill card flashes at (0, 0) over the first card and steals its hover.
        card.setGeometry(self.grid_clips.visualItemRect(item))
        self.grid_clips.setItemWidget(item, card)
        self._fade_in_new_card(card, item)

        # Progressive rematerialize / Size rebuild must re-apply the purple ring —
        # new ClipCards start unselected while `_clips_visual_selected_rows` can
        # still claim this row (early-return then leaves a ghost on the old widget).
        try:
            want = False
            if (
                getattr(self, "_library_panel_mode", "clips") == "clips"
                and hasattr(self.ui, "table_clips")
            ):
                want = self._clip_key(clip_path) in self._table_selected_clip_keys()
            card.set_selected(want)
        except Exception:
            pass

        live = getattr(self, "_clip_live_paths", None)
        if not isinstance(live, set):
            live = set()
            self._clip_live_paths = live
        if clip_path:
            live.add(os.path.normcase(os.path.normpath(str(clip_path))))
        return card

    def refresh_library_datetime_displays(self) -> None:
        """Reformat clip/rendered date cells from stamps — no folder rescan."""
        from datetime import datetime

        from steempeg.library.scan import clip_folder_recorded_at
        from steempeg.ui.library.grid_view import ClipCard

        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            for row in range(table.rowCount()):
                name_item = table.item(row, 0)
                date_item = table.item(row, 2)
                if name_item is None or date_item is None:
                    continue
                path = name_item.data(Qt.UserRole)
                dt = clip_folder_recorded_at(path) if path else None
                if dt is None:
                    raw = (date_item.text() or "").replace("\n", " at ")
                    qdt = parse_clip_datetime_text(raw)
                    if qdt is None:
                        continue
                    dt = datetime(
                        qdt.date().year(),
                        qdt.date().month(),
                        qdt.date().day(),
                        qdt.time().hour(),
                        qdt.time().minute(),
                        qdt.time().second(),
                    )
                new_date = format_clip_date(dt)
                new_time = format_clip_time(dt)
                date_item.setText(f"{new_date}\n{new_time}")

                dur_item = table.item(row, 3)
                dur = dur_item.text() if dur_item else ""
                title = (name_item.text() or "").strip()
                footer = self._clip_card_footer_text(title, f"{new_date}\n{new_time}", dur)

                grid = getattr(self, "grid_clips", None)
                if grid is not None:
                    for i in range(grid.count()):
                        gitem = grid.item(i)
                        if gitem is None or gitem.data(Qt.UserRole) != row:
                            continue
                        card = grid.itemWidget(gitem)
                        if isinstance(card, ClipCard):
                            card.set_date_footer(footer)
                        break

        # Rendered videos — reformat from file mtime (stored or live).
        rendered = getattr(self, "table_rendered", None)
        if rendered is not None:
            for row in range(rendered.rowCount()):
                name_item = rendered.item(row, 0)
                date_item = rendered.item(row, 2)
                if name_item is None or date_item is None:
                    continue
                path = name_item.data(Qt.ItemDataRole.UserRole)
                mtime = date_item.data(Qt.ItemDataRole.UserRole)
                dt = None
                if mtime:
                    try:
                        dt = datetime.fromtimestamp(float(mtime))
                    except (TypeError, ValueError, OSError):
                        dt = None
                if dt is None and path and os.path.isfile(path):
                    try:
                        dt = datetime.fromtimestamp(os.path.getmtime(path))
                    except OSError:
                        dt = None
                if dt is None:
                    continue
                new_date = format_clip_date(dt)
                new_time = format_clip_time(dt)
                date_item.setText(f"{new_date}\n{new_time}")
                date_item.setData(Qt.ItemDataRole.UserRole, float(dt.timestamp()))
                size_item = rendered.item(row, 3)
                size_str = size_item.text() if size_item else ""
                is_unknown = (name_item.text() or "").strip().lower().startswith("unknown")
                footer = (
                    f"Unknown • {size_str}"
                    if is_unknown
                    else f"{new_date}\n{new_time} • {size_str}"
                )
                grid_r = getattr(self, "grid_rendered", None)
                if grid_r is not None:
                    for i in range(grid_r.count()):
                        gitem = grid_r.item(i)
                        if gitem is None or gitem.data(Qt.ItemDataRole.UserRole) != row:
                            continue
                        card = grid_r.itemWidget(gitem)
                        if card is not None and hasattr(card, "set_date_footer"):
                            card.set_date_footer(footer)
                        elif card is not None and hasattr(card, "date_lbl"):
                            card.date_lbl.setText(footer)
                        break

        self._refresh_selected_clip_header_datetime()

    def _refresh_selected_clip_header_datetime(self) -> None:
        """Update player header / Clip info date line for the active selection."""
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is None:
            return
        row = table.currentRow()
        if row < 0:
            return
        name_item = table.item(row, 0)
        date_item = table.item(row, 2)
        if name_item is None or date_item is None:
            return
        date_part, _, time_part = (date_item.text() or "").partition("\n")
        dur_item = table.item(row, 3)
        duration = dur_item.text() if dur_item else ""
        try:
            from steempeg.ui.player_header_layout import set_player_header_game_text

            set_player_header_game_text(
                self,
                title=(name_item.text() or "").strip(),
                date=date_part.strip(),
                time=time_part.strip(),
                duration=duration,
            )
        except Exception:
            logging.exception("header datetime refresh failed")

    def refresh_portable_clip_queue_badges(self) -> None:
        """Update queue # overlays on clip grid cards (desktop + portable)."""
        self.refresh_clip_queue_badges()

    def refresh_clip_queue_badges(self) -> None:
        """Update queue # overlays without rebuilding the grid.

        Hidden while Left (``_queue_scheme_deferred`` / not ``_queue_is_active``);
        restored on Resume when jobs still match.
        """
        grid = getattr(self, "grid_clips", None)
        if grid is None or not hasattr(self, "render_queue"):
            return

        # Leave keeps jobs but drops queue-mode chrome — including ClipCard circles.
        show_badges = True
        if hasattr(self, "_queue_is_active"):
            show_badges = bool(self._queue_is_active())

        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            card = grid.itemWidget(item)
            if not isinstance(card, ClipCard):
                continue
            clip_path = item.data(Qt.UserRole + 1)
            if not clip_path or not show_badges:
                card.set_queue_badge(None)
                continue
            jobs = self.render_queue.find_all_by_clip_path(clip_path)
            if not jobs:
                card.set_queue_badge(None)
            else:
                card.set_queue_badge(
                    membership=[
                        (int(j.queue_index), render_status_color(j.status, "#ffcc00"))
                        for j in jobs
                    ]
                )

    def _clip_grid_column_count_for(self, grid) -> int:
        if grid is None:
            return 1
        viewport_w = max(1, grid.viewport().width())
        spacing = max(0, int(grid.spacing()))
        cell = max(1, _clips_card_cell_size(self).width())
        return max(1, (viewport_w + spacing) // (cell + spacing))

    def _ensure_clip_edge_role_hooks(self) -> None:
        """Re-shelf ClipCards when the grid scrollbar moves (viewport flush)."""
        if getattr(self, "_clip_edge_role_timer", None) is None:
            parent = getattr(self, "ui", None)
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.setInterval(16)
            timer.timeout.connect(self.sync_clip_card_edge_roles)
            self._clip_edge_role_timer = timer
        connected = getattr(self, "_clip_edge_role_bars", None)
        if connected is None:
            connected = set()
            self._clip_edge_role_bars = connected
        for name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, name, None)
            if grid is None:
                continue
            bar = grid.verticalScrollBar()
            if bar is None or id(bar) in connected:
                continue
            bar.valueChanged.connect(self._schedule_clip_card_edge_sync)
            connected.add(id(bar))

    def _schedule_clip_card_edge_sync(self, *_args) -> None:
        self._ensure_clip_edge_role_hooks()
        timer = getattr(self, "_clip_edge_role_timer", None)
        if timer is not None:
            timer.start()

    def sync_clip_card_edge_roles(self) -> None:
        """SteempegUI: square shelf flush on the rows kissing the panel.

        First/last *on-screen* rows, not first/last in the filtered dataset —
        otherwise a last-row card keeps a square bottom after filters move it
        into the middle, and the row on the panel floor stays fully round.
        """
        from steempeg.ui.clip_card_style import (
            CARD_STYLE_STEEMPEG_UI,
            get_clip_card_style,
        )
        from steempeg.ui.library.grid_view import ClipCard

        self._ensure_clip_edge_role_hooks()
        shelf = get_clip_card_style() == CARD_STYLE_STEEMPEG_UI

        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            if shelf:
                # Only force layout when visualRects are still empty — calling
                # doItemsLayout on every edge sync (startup ×3) stuttered marquees.
                need_layout = False
                for i in range(min(grid.count(), 8)):
                    item = grid.item(i)
                    if item is None or item.isHidden():
                        continue
                    idx = grid.indexFromItem(item)
                    if not idx.isValid():
                        continue
                    vr = grid.visualRect(idx)
                    if vr.width() <= 0 or vr.height() <= 0:
                        need_layout = True
                        break
                if need_layout:
                    try:
                        grid.doItemsLayout()
                    except Exception:
                        pass
            vp = grid.viewport()
            vp_rect = vp.rect() if vp is not None else QRect()
            spacing = max(0, int(grid.spacing()))
            cell_h = max(1, _clips_card_cell_size(self).height() + spacing)
            on_screen: list[tuple[int, ClipCard]] = []
            off_screen: list = []
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None or item.isHidden():
                    continue
                card = grid.itemWidget(item)
                if not isinstance(card, ClipCard):
                    continue
                if not shelf:
                    off_screen.append(card)
                    continue
                idx = grid.indexFromItem(item)
                vr = grid.visualRect(idx) if idx.isValid() else QRect()
                if vr.width() <= 0 or vr.height() <= 0:
                    off_screen.append(card)
                    continue
                if vp_rect.isValid() and not vr.intersects(vp_rect):
                    off_screen.append(card)
                    continue
                on_screen.append((int(vr.y()), card))
            for card in off_screen:
                card.set_edge_role("mid")
            if not shelf or not on_screen:
                continue
            buckets: dict[int, list] = {}
            for y, card in on_screen:
                buckets.setdefault(y // cell_h, []).append(card)
            keys = sorted(buckets)
            top_k, bot_k = keys[0], keys[-1]
            for key, row_cards in buckets.items():
                if top_k == bot_k:
                    role = "both"
                elif key == top_k:
                    role = "top"
                elif key == bot_k:
                    role = "bottom"
                else:
                    role = "mid"
                for card in row_cards:
                    card.set_edge_role(role)

    def refresh_clip_card_styles(self, style: str | None = None) -> str:
        """Apply SteempegUI / Square / Round chrome across Clips + Rendered grids."""
        from steempeg.ui.clip_card_style import get_clip_card_style, set_clip_card_style
        from steempeg.ui.library.grid_view import ClipCard

        if style is not None:
            set_clip_card_style(style)
        applied = get_clip_card_style()
        for grid_name in ("grid_clips", "grid_rendered"):
            grid = getattr(self, grid_name, None)
            if grid is None:
                continue
            for i in range(grid.count()):
                item = grid.item(i)
                if item is None:
                    continue
                card = grid.itemWidget(item)
                if isinstance(card, ClipCard):
                    card.reapply_card_style()
        self.sync_clip_card_edge_roles()
        return applied

    def _notify_update_center_library_ready(self) -> None:
        if getattr(self, "_active_update_center", None) is not None:
            QTimer.singleShot(0, self.ui, self._resume_update_center_after_clip_scan)

    def _sync_library_scan_interaction_lock(self, *, busy: bool) -> None:
        """Roskomnadzor mode: while clips are loading, freeze Queue + Clips Manager."""
        enabled = not busy
        wait_tip = "Wait until library finishes loading…"
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            try:
                panel.setEnabled(enabled)
            except RuntimeError:
                pass
        sidebar = getattr(self, "_portable_queue_sidebar", None)
        if sidebar is not None:
            try:
                sidebar.setEnabled(enabled)
            except RuntimeError:
                pass
        for name in ("btn_portable_render",):
            btn = getattr(self, name, None)
            if btn is not None:
                try:
                    btn.setEnabled(enabled)
                except RuntimeError:
                    pass
        # Choose a Clip stays clickable during scan so the user can open the sheet
        # and see the grayed library; grid/table remain locked below.
        hold_visual_lock = not busy and getattr(self, "_refresh_visual_active", False)
        if not hold_visual_lock:
            for name in ("grid_clips", "table_clips"):
                w = getattr(self, name, None) or getattr(getattr(self, "ui", None), name, None)
                if w is not None:
                    try:
                        w.setEnabled(enabled)
                    except RuntimeError:
                        pass
            # Sorting + Filters are unsafe while the clips table is rebuilding.
            combo = getattr(self, "combo_sort", None)
            if combo is not None:
                try:
                    combo.setEnabled(enabled)
                    combo.setToolTip("" if enabled else wait_tip)
                except RuntimeError:
                    pass
            pill = getattr(self, "btn_filter_pill", None)
            if pill is not None:
                try:
                    pill.setEnabled(enabled)
                    pill.setToolTip("Filters" if enabled else wait_tip)
                except RuntimeError:
                    pass
        if busy:
            btn_refresh = getattr(self, "btn_refresh", None)
            if btn_refresh is not None and hasattr(btn_refresh, "set_busy"):
                try:
                    btn_refresh.set_busy(True)
                except RuntimeError:
                    pass
        if not busy:
            self._schedule_filter_menu_prepare()
            self._notify_update_center_library_ready()
        if busy:
            for attr in ("filter_menu", "rendered_filter_menu"):
                menu = getattr(self, attr, None)
                if menu is not None:
                    try:
                        menu.hide()
                        menu.deleteLater()
                    except RuntimeError:
                        pass
                    setattr(self, attr, None)
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                # Quiet top-ups keep the shelf unlocked; root mutations stay guarded.
                picker_busy = bool(busy) and not getattr(
                    self, "_scan_append_new_only", False
                )
                if not picker_busy and getattr(self, "_progressive_clips_worker", None) is not None:
                    picker_busy = True
                picker.set_busy(picker_busy)
                picker.main_btn.setEnabled(not self._library_folder_changes_locked())
            except RuntimeError:
                pass
        try:
            from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

            if busy:
                inserted = int(getattr(self, "_scan_inserted", 0) or 0)
                total = int(getattr(self, "_scan_total", 0) or 0)
                if total > 0 and inserted > 0:
                    pct = min(99.0, 100.0 * inserted / total)
                    sync_portable_library_scan_badge(self, percent=pct, searching=False)
                else:
                    sync_portable_library_scan_badge(self, searching=True)
            else:
                sync_portable_library_scan_badge(self, clear=True)
        except Exception:
            pass

    def _clips_library_accepts_selection(self) -> bool:
        return not getattr(self, "_clips_scan_active", False)

    def _library_scan_status_active(self, source: str) -> bool:
        """Only the visible library panel drives the footer — except during startup."""
        if getattr(self, "_startup_library_scan_active", False):
            if source == "clips" and getattr(self, "_clips_scan_active", False):
                return True
            if source == "rendered" and getattr(self, "_rendered_scan_active", False):
                return True
            return False
        return getattr(self, "_library_panel_mode", "clips") == source

    def _maybe_start_deferred_rendered_scan(self) -> None:
        if not getattr(self, "_defer_rendered_scan_until_clips_done", False):
            return
        self._defer_rendered_scan_until_clips_done = False
        if hasattr(self, "scan_rendered_outputs"):
            self.scan_rendered_outputs()

    def _on_scan_discovering(self, total: int, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        # Progress should reflect real UI insert, not just worker scan speed.
        if total > 0:
            self._scan_total = int(total)
            self._scan_inserted = 0
        # Quiet Skip top-up: stay Ready until something new actually appears.
        if getattr(self, "_scan_append_new_only", False):
            if total <= 0:
                return
            if hasattr(self, "update_status_indicator"):
                self.update_status_indicator(
                    f"Found {total} new clip(s)", "busy", scan_phase="search"
                )
            return
        if hasattr(self, "update_status_indicator") and getattr(self, "_clips_scan_active", False):
            if total <= 0:
                self.update_status_indicator("Searching for clips…", "busy", scan_phase="search")
            else:
                self.update_status_indicator(f"Found {total} clips", "busy", scan_phase="search")
            try:
                from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

                sync_portable_library_scan_badge(self, searching=True)
            except Exception:
                pass

    def _on_scan_clip_ready(self, row: ScannedClip, index: int, total: int, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        # Insert in small batches on a timer so the UI stays smooth and clips appear
        # 1-by-1 instead of stalling then dropping big chunks.
        pending = getattr(self, "_scan_pending_rows", None)
        if pending is None:
            pending = []
            self._scan_pending_rows = pending
        pending.append((row, index, total))

        if not getattr(self, "_scan_flush_scheduled", False):
            self._scan_flush_scheduled = True
            QTimer.singleShot(0, lambda g=generation: self._flush_scanned_clips(g))

    def _flush_scanned_clips(self, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            self._scan_flush_scheduled = False
            self._scan_pending_rows = []
            self._scan_finalize_pending = None
            return

        self._scan_flush_scheduled = False
        pending = getattr(self, "_scan_pending_rows", [])
        if not pending:
            finalize = getattr(self, "_scan_finalize_pending", None)
            if finalize is not None:
                stats, gen, announce = finalize
                if gen == getattr(self, "_scan_generation", 0):
                    self._scan_finalize_pending = None
                    self._finalize_scan_finished(stats, gen, announce)
            return

        if getattr(self, "_scan_snapshot_restore", False):
            batch = 12
        elif getattr(self, "_clips_progressive_active", False):
            # Placeholders only — cheap enough for bigger batches.
            batch = 24
        else:
            batch = 4
        inserted_before = int(getattr(self, "_scan_inserted", 0))
        n = min(batch, len(pending))
        last_row = None

        table = getattr(self.ui, "table_clips", None)
        grid = getattr(self, "grid_clips", None)
        if table is not None:
            table.setUpdatesEnabled(False)
        try:
            for _ in range(n):
                row, index, total = pending.pop(0)
                if getattr(self, "_scan_append_new_only", False):
                    # Drop FG/BG already listed for this Steam session before CLIP lands
                    # (including CLIP packages whose nested FG stamp differs).
                    existing_rows = getattr(self, "_library_clip_rows", None) or []
                    existing_paths = [str(r.full_path) for r in existing_rows]
                    dropped = session_duplicate_paths_to_drop(
                        existing_paths + [row.full_path],
                        preferred_roots=list(
                            getattr(self, "clips_folders", None) or []
                        ),
                    )
                    losers = [
                        p
                        for p in dropped
                        if os.path.normpath(p) != os.path.normpath(row.full_path)
                    ]
                    if losers:
                        self._remove_library_clip_paths_from_ui(losers)
                self._insert_scanned_clip_row(row)
                last_row = row
        finally:
            if table is not None:
                table.setUpdatesEnabled(True)
            # Qt coalesces painting until this callback returns. Toggling grid
            # updates invalidates every existing card/effect for each scan tick.
            # Leave its current paint state alone when appending new items.

        self._scan_inserted = inserted_before + n
        if (
            last_row is not None
            and hasattr(self, "update_status_indicator")
            and getattr(self, "_clips_scan_active", False)
            and not getattr(self, "_scan_append_new_only", False)
        ):
            inserted = inserted_before + n
            self._scan_inserted = inserted
            denom = int(getattr(self, "_scan_total", 0) or 0) or inserted or 1
            label = last_row.game_name.strip() or os.path.basename(last_row.full_path)
            pct = int(100 * inserted / denom) if denom else 0
            if inserted >= denom and getattr(self, "_scan_finalize_pending", None) is None:
                pct = min(pct, 99)
            verb = (
                "Restoring"
                if getattr(self, "_scan_snapshot_restore", False)
                else "Loading"
            )
            self.update_status_indicator(
                f"{verb} {inserted}/{denom} — {label} ({pct}%)",
                "busy",
                scan_phase="loading",
            )
            try:
                from steempeg.ui.portable.chrome import sync_portable_library_scan_badge

                sync_portable_library_scan_badge(self, percent=float(pct), searching=False)
            except Exception:
                pass

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        self._schedule_clip_card_edge_sync()
        # Build ClipCards for the first screen only. Later rows stay placeholders
        # until they scroll into view. One paint per batch, not per clip.
        if getattr(self, "_clips_progressive_active", False) and not self._clips_first_screen_filled():
            # Do not restart the timer. A batch every 20ms was postponing the
            # 50ms build forever, so the grid stayed empty until a stall.
            self._schedule_clips_viewport_refresh(50, keep=True)

        if pending:
            self._scan_flush_scheduled = True
            # Yield so maximize / density layout can paint between batches.
            delay = 0 if getattr(self, "_scan_snapshot_restore", False) else 20
            QTimer.singleShot(delay, lambda g=generation: self._flush_scanned_clips(g))
            return

        # pending is empty; finalization is handled at the top of this method.
        finalize = getattr(self, "_scan_finalize_pending", None)
        if finalize is not None:
            stats, gen, announce = finalize
            if gen == getattr(self, "_scan_generation", 0):
                self._scan_finalize_pending = None
                self._finalize_scan_finished(stats, gen, announce)
                QTimer.singleShot(0, self.sync_clip_card_edge_roles)
                QTimer.singleShot(50, self.sync_clip_card_edge_roles)

    def _release_clips_grid_updates(self, grid=None) -> None:
        """Allow the Clips grid to paint again after a batch insert.

        Updates are turned off only while the rows go in, so one batch does not
        repaint once per clip. They come back before the function returns.
        Leaving them off blanked the cards that were already on screen.
        """
        if grid is None:
            grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        try:
            grid.setUpdatesEnabled(True)
        except RuntimeError:
            pass

    def _on_scan_finished(self, stats, generation: int, announce_duplicates: bool) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return

        # Discovery count can include folders that fail health/parse; use the real total.
        if int(stats.clip_count) > 0:
            self._scan_total = int(stats.clip_count)

        # Do not mark the scan as finished until the UI insertion queue drains.
        # Otherwise unrelated "Ready" updates reset the progress bar mid-load.
        pending = getattr(self, "_scan_pending_rows", [])
        if pending or getattr(self, "_scan_flush_scheduled", False):
            self._scan_finalize_pending = (stats, generation, announce_duplicates)
            return

        self._finalize_scan_finished(stats, generation, announce_duplicates)

    def _prepare_all_scan_cards(self, stats, generation: int, announce_duplicates: bool) -> None:
        """Finish eager scans in GUI-sized slices before unlocking the library."""
        if generation != getattr(self, "_scan_generation", 0):
            return
        if not getattr(self, "_clips_eager_cards_pending", False):
            return
        grid = getattr(self, "grid_clips", None)
        cursor = getattr(self, "_scan_eager_card_cursor", None)
        if cursor is None:
            # Keep the first screen stable throughout scanning. Publish all
            # remaining slots once, then populate them without viewport gating.
            self._publish_deferred_scan_grid_rows()
            self._stop_clips_idle_fill()
            self._clips_progressive_active = False
            self._scan_eager_card_cursor = 0
            if grid is not None and grid.count():
                if hasattr(self, "update_status_indicator"):
                    self.update_status_indicator(
                        f"Preparing cards 0/{grid.count()} (0%)", "busy", scan_phase="loading"
                    )
                QTimer.singleShot(
                    _CLIP_EAGER_CARD_GAP_MS,
                    lambda: self._prepare_all_scan_cards(stats, generation, announce_duplicates),
                )
                return
            cursor = 0
        total = grid.count() if grid is not None else 0
        previous = cursor
        deadline = time.perf_counter() + _CLIP_EAGER_CARD_BUDGET_S
        while cursor < total:
            item = grid.item(cursor)
            if grid.itemWidget(item) is None:
                self._attach_clip_card_to_grid_item(item)
            cursor += 1
            if time.perf_counter() >= deadline:
                break
        self._scan_eager_card_cursor = cursor
        if cursor < total:
            if cursor * 25 // total != previous * 25 // total and hasattr(self, "update_status_indicator"):
                self.update_status_indicator(
                    f"Preparing cards {cursor}/{total} ({cursor * 100 / total:.1f}%)",
                    "busy", scan_phase="loading",
                )
            QTimer.singleShot(
                _CLIP_EAGER_CARD_GAP_MS,
                lambda: self._prepare_all_scan_cards(stats, generation, announce_duplicates),
            )
            return
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._finalize_scan_finished(stats, generation, announce_duplicates)

    def _finalize_scan_finished(self, stats, generation: int, announce_duplicates: bool) -> None:
        """Run the original scan-finished logic once both worker + UI insert are done."""
        if generation != getattr(self, "_scan_generation", 0):
            return
        if getattr(self, "_clips_eager_cards_pending", False):
            self._prepare_all_scan_cards(stats, generation, announce_duplicates)
            return
        self._release_clips_grid_updates()
        # Once the first screen is populated, keep its item model stable while
        # the worker scans off-screen clips. Publish the remaining placeholders
        # together before the final sort, rather than relaying the shelf per +1.
        self._publish_deferred_scan_grid_rows()

        worker = getattr(self, "_library_scan_worker", None)
        if worker is not None:
            self._ensure_clip_health_cache()
            self._clip_health_cache.update(worker.health_cache)
            self._save_clip_health_cache()
            for app_id, name in worker.game_names_cache.items():
                if app_id not in self.game_names_cache:
                    self.game_names_cache[app_id] = name
            if worker.game_names_cache:
                self.save_json_cache()
        self._library_scan_worker = None

        quiet_append = bool(getattr(self, "_scan_append_new_only", False))
        light_req = bool(getattr(self, "_light_refresh_clips_requested", False))
        light_pruned = bool(getattr(self, "_light_refresh_clips_pruned", False))
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        added_count = int(getattr(stats, "clip_count", 0) or 0)
        do_steam_meta = bool(getattr(self, "_startup_refresh_steam_meta", False))
        # Lazy Refresh borrows Progressive's viewport cards but is still a full scan
        # (real durations, poster/icon backfill) — only launch Progressive skips those.
        lazy_refresh = bool(getattr(self, "_clips_refresh_lazy", False))
        self._clips_refresh_lazy = False
        progressive_launch = (
            bool(getattr(self, "_clips_progressive_active", False)) and not lazy_refresh
        )
        # Custom apply_sorting owns order — Qt auto-sort must stay off (see apply_sorting).
        self.ui.table_clips.setSortingEnabled(False)
        self.ui.table_clips.horizontalHeader().setSectionsClickable(False)
        # Snapshot order is already the last-session order — never re-apply
        # Default sort on Skip restore (that alone made Skip feel like a rescan).
        snapshot_restore = bool(getattr(self, "_scan_snapshot_restore", False))
        if quiet_append and added_count == 0:
            pass
        elif not snapshot_restore:
            LibraryMixin.apply_sorting(self)
        else:
            if hasattr(self, "fast_sync_grid"):
                self.fast_sync_grid()

        if quiet_append and added_count > 0:
            # CLIP often appears after FG for the same Steam session — drop the loser.
            self._purge_inferior_session_siblings()
        if (
            not quiet_append
            and not snapshot_restore
            and not progressive_launch
        ):
            # Full startup will re-download all icons shortly — skip the
            # missing-only backfill (would race / duplicate CDN work).
            if not do_steam_meta:
                self._backfill_missing_game_icons()
            self._schedule_clip_poster_backfill()
        elif quiet_append and added_count > 0:
            if getattr(self, "_clips_progressive_active", False):
                if hasattr(self, "_schedule_clips_viewport_refresh"):
                    self._schedule_clips_viewport_refresh(0)
            elif hasattr(self, "_schedule_clip_poster_backfill"):
                self._schedule_clip_poster_backfill()

        if not (quiet_append and added_count == 0):
            self._persist_clips_library_snapshot()
        self._scan_append_new_only = False
        self._scan_snapshot_restore = False
        want_append = bool(getattr(self, "_snapshot_append_new_after", False))
        self._snapshot_append_new_after = False

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        if not getattr(self, "_preview_clip_path", None):
            self._saved_clips_selection_path = ""
            if hasattr(self, "_clear_clips_selection_visual"):
                self._clear_clips_selection_visual()

        will_scan_rendered = getattr(self, "_defer_rendered_scan_until_clips_done", False)
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._maybe_finish_refresh_visual_feedback()
        if hasattr(self, "update_status_indicator"):
            if not will_scan_rendered:
                if getattr(self, "_startup_library_scan_active", False) and hasattr(self, "preload_render_history"):
                    self._startup_library_scan_active = False
                    self.preload_render_history(announce=True)
                else:
                    self.update_status_indicator("Ready", "ready")
            else:
                self.update_status_indicator("Clips loaded — scanning rendered files…", "busy", scan_phase="search")

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        self._maybe_start_deferred_rendered_scan()

        if do_steam_meta:
            self._startup_refresh_steam_meta = False
            # List is up; icons then names follow on background workers.
            QTimer.singleShot(0, self._start_startup_steam_meta_refresh)
        elif (
            (not quiet_append or snapshot_restore)
            or (quiet_append and added_count > 0 and not light_req)
        ):
            QTimer.singleShot(0, lambda: self._start_startup_steam_meta_refresh(icons_only=True))

        QTimer.singleShot(0, self._sync_library_scrollbars)
        if (
            getattr(self, "_library_panel_mode", "") == "screenshots"
            and hasattr(self, "_schedule_screenshots_grid_reflow")
        ):
            # Scan unlock / scrollbar policy settle can leave IconMode at 2 cols.
            QTimer.singleShot(0, lambda: self._schedule_screenshots_grid_reflow(0))
            QTimer.singleShot(80, lambda: self._schedule_screenshots_grid_reflow(0))

        if snapshot_restore and want_append:
            # Quiet top-up long after paint — must not compete with first frame.
            QTimer.singleShot(2500, self._append_new_clips_only)
        if quiet_append:
            if added_count > 0:
                # New folders often land before MPD duration is written — backfill
                # after a short settle, then once more for still-recording clips.
                QTimer.singleShot(800, lambda: self._schedule_clip_duration_backfill(live_only=False))
                QTimer.singleShot(5000, lambda: self._schedule_clip_duration_backfill(live_only=False))
        elif progressive_launch:
            # Progressive discover paints ``--:--`` placeholders; durations are
            # filled from MPD after discover finishes (see progressive finished).
            pass
        elif snapshot_restore:
            QTimer.singleShot(400, self._schedule_clip_duration_backfill)
        else:
            QTimer.singleShot(0, self._schedule_clip_duration_backfill)

        if announce_duplicates and stats.duplicate_count:
            noun = "duplicate" if stats.duplicate_count == 1 else "duplicates"
            steempeg_information(
                self.ui,
                "Duplicate clips ignored",
                f"Ignored {stats.duplicate_count} {noun} across folders.\n\n"
                "The same clip was found in more than one library folder; only one "
                "copy is shown (the primary library folder wins).",
            )
            logging.info(
                "Library scan ignored %d session duplicate(s) across folders",
                stats.duplicate_count,
            )

        if hasattr(self, "sync_library_filter_view") and (
            not quiet_append or added_count > 0 or light_pruned
        ):
            self.sync_library_filter_view()

        logging.info(
            "Library scan: roots=%s clips=%d healthy=%d issues=%d dead=%d "
            "ignored_duplicates=%d fast=%s quiet_append=%s snapshot=%s",
            stats.library_roots,
            stats.clip_count,
            stats.health_counts.get("healthy", 0),
            stats.health_counts.get("issues", 0),
            stats.health_counts.get("dead", 0),
            stats.duplicate_count,
            stats.fast,
            quiet_append,
            snapshot_restore,
        )

    def _on_scan_error(self, message: str, generation: int) -> None:
        if generation != getattr(self, "_scan_generation", 0):
            return
        if getattr(getattr(self, "_startup_measurement", None), "result", True) is None:
            self._startup_metrics_failed = True
        self._clips_eager_cards_pending = False
        self._scan_eager_card_cursor = None
        self._light_refresh_clips_requested = False
        self._light_refresh_clips_pruned = False
        self._library_scan_worker = None
        self._startup_refresh_steam_meta = False
        logging.error("Library scan failed: %s", message)
        self._clips_refresh_lazy = False
        self._publish_deferred_scan_grid_rows()
        self._release_clips_grid_updates()
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._maybe_finish_refresh_visual_feedback()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Scan error", "error")
        QTimer.singleShot(0, self._sync_library_scrollbars)
        self._maybe_start_deferred_rendered_scan()

    def _persist_clips_library_snapshot(self) -> None:
        """Write the current Clips Manager list for Skip startup restores."""
        roots = [f for f in (getattr(self, "clips_folders", None) or []) if f]
        rows = list(getattr(self, "_library_clip_rows", None) or [])
        try:
            save_clips_library_cache(
                getattr(self, "cache_dir", None),
                library_roots=roots,
                clips=rows,
            )
        except Exception:
            logging.exception("Failed to save clips library snapshot")

    def _snapshot_local_poster_only(self, clip_path: str) -> str:
        """Skip paint: probe local poster cache only (no library-root I/O)."""
        cache_dir = getattr(self, "cache_dir", None)
        if not cache_dir or not clip_path:
            return ""
        try:
            candidate = clip_poster_cache_path_nostat(cache_dir, clip_path)
            if os.path.isfile(candidate) and os.path.getsize(candidate) > 0:
                return candidate
        except OSError:
            pass
        return ""

    # ----- Progressive library load (viewport-lazy ClipCards) -----

    def _ensure_clips_viewport_lazy_hooks(self) -> None:
        """Install the scroll and resize hooks for viewport filling once."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        if getattr(self, "_clips_viewport_hooks_installed", False):
            return
        idle = QTimer(grid)
        idle.setSingleShot(True)
        idle.setInterval(_CLIP_SCROLL_IDLE_MS)
        idle.timeout.connect(self._clips_on_scroll_idle)
        self._clips_viewport_timer = idle
        self._clips_scroll_active = False
        self._clip_live_paths = set()
        # Discover runs before ShowWindow. The grid's Show (not only a later
        # resize) is what reveals the real 2K pane.
        filt = _ClipsViewportFilter(self, grid)
        self._reset_clips_seen()
        self._clips_scroll_offset = grid.verticalOffset()
        self._clips_viewport_resize_filter = filt
        grid.installEventFilter(filt)
        grid.viewport().installEventFilter(filt)
        bar = grid.verticalScrollBar()
        if bar is not None:
            bar.installEventFilter(filt)
            bar.valueChanged.connect(self._on_clips_scroll)
            bar.rangeChanged.connect(self._on_clips_scroll_range)
            bar.sliderReleased.connect(self._clips_on_scroll_idle)
        grid.model().modelReset.connect(self._reset_clips_seen)
        self._clips_viewport_hooks_installed = True

    def _on_clips_scroll_range(self, *_args) -> None:
        """Sheet open / layout grow — scrollbar appears without a wheel tick."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        self._clips_last_painted_view = None
        if getattr(self, "_clips_scan_active", False) and self._clips_first_screen_filled():
            # Range grows on every inserted row during Refresh — not a real resize.
            return
        if getattr(self, "_clips_scan_active", False):
            # Same reason: do not postpone the first screen for another 50ms
            # on every batch. The scan flush already asked for a fill.
            self._schedule_clips_viewport_refresh(0, keep=True)
            return
        self._schedule_clips_viewport_refresh(50, keep=True)

    def _stop_progressive_clips_discover(self) -> None:
        worker = getattr(self, "_progressive_clips_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(2000)
        self._progressive_clips_worker = None
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                if not getattr(self, "_clips_scan_active", False):
                    picker.set_busy(False)
            except RuntimeError:
                pass

    def _seed_progressive_clips_from_cache(self, library_roots: list[str]) -> set[str]:
        """Paint cached clip placeholders + first visible shelf before ``show()``."""
        from steempeg.core.steam_recording_metadata import is_temporary_steam_clip
        from steempeg.library.scan import clip_folder_default_sort_key

        rows = clips_from_library_cache(
            getattr(self, "cache_dir", None),
            library_roots=library_roots,
            require_exists=False,
        )
        if not rows:
            return set()

        root_keys = {os.path.normcase(os.path.normpath(r)) for r in library_roots if r}
        rows = [
            row
            for row in rows
            if os.path.normcase(os.path.normpath(row.full_path)) not in root_keys
        ]
        if not rows:
            return set()

        rows.sort(
            key=lambda r: (
                -float(clip_folder_default_sort_key(r.full_path)),
                os.path.normcase(os.path.normpath(str(r.full_path or ""))),
            )
        )

        # Synchronously validate only the top visible window so deleted/temporary
        # Steam folders never flash on screen, without scanning off-screen rows.
        seeded: list[ScannedClip] = []
        validated = 0
        for idx, row in enumerate(rows):
            if validated < 24:
                path = row.full_path
                if not os.path.isdir(path):
                    continue
                if (
                    os.path.basename(path).lower().startswith("clip_")
                    and is_temporary_steam_clip(path)
                ):
                    continue
                validated += 1
                seeded.append(row)
            else:
                seeded.extend(rows[idx:])
                break
        if not seeded:
            return set()

        table = self.ui.table_clips
        grid = getattr(self, "grid_clips", None)
        seeded_keys: set[str] = set()
        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            for row in seeded:
                key = os.path.normcase(os.path.normpath(row.full_path))
                if not key or key in seeded_keys:
                    continue
                seeded_keys.add(key)
                self._insert_scanned_clip_row(row)

            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            if (isinstance(saved, dict) and saved.get("active")) or search_q:
                active = isinstance(saved, dict) and bool(saved.get("active"))
                match_none = active and bool(saved.get("match_none"))
                for r in range(table.rowCount()):
                    if not match_none:
                        if active and self._library_filter_row_matches(r, saved):
                            continue
                        if not active and self._clip_row_matches_search(r, search_q):
                            continue
                    table.setRowHidden(r, True)
                    if grid is not None and r < grid.count():
                        gitem = grid.item(r)
                        if gitem is not None:
                            gitem.setHidden(True)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        painted = 0
        if grid is not None and grid.count():
            slots = self._clips_fitted_slot_count()
            if slots <= 0:
                slots = min(grid.count(), 12)
            for item in self._clips_shelf_items(slots):
                if grid.itemWidget(item) is None:
                    self._materialize_clip_grid_item(item)
                    painted += 1
            if painted and hasattr(self, "sync_clip_card_edge_roles"):
                self.sync_clip_card_edge_roles()
        logging.info(
            "Progressive Clips pre-seed: %d cached placeholders, %d initial cards painted",
            len(seeded_keys),
            painted,
        )
        return seeded_keys

    def start_progressive_clips_library(self) -> bool:
        """Paint Clips placeholders fast; materialize cards as the viewport scrolls."""
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return False

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = list(getattr(self, "clips_folders", None) or [])
        if not library_roots:
            return False

        self._ensure_clips_viewport_lazy_hooks()
        self._stop_library_scan()
        self._stop_progressive_clips_discover()
        self._stop_clips_idle_fill()
        self._stop_clip_poster_backfill()
        self._stop_clip_duration_backfill()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = False
        self._scan_snapshot_restore = False
        self._clips_progressive_active = True
        # Shelf count is meaningless until the window is on screen.
        self._clips_startup_fill_pending = True
        self._clips_fit_retries = 0
        self._clips_fit_seen_height = None
        self._clips_fit_window_seen = False
        self._progressive_side_libs_pending = False
        self._progressive_quiet_hydrate = False
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        self._clips_visual_selected_rows = set()
        self._clip_live_paths = set()
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()

        table = self.ui.table_clips
        grid = getattr(self, "grid_clips", None)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        if grid is not None:
            self._grid_anchor_item = None
            self._grid_anchor_index = -1
            grid.clear()

        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        self._clips_scan_active = False
        self._progressive_seeded_keys: set[str] = set()
        self._progressive_live_keys: set[str] = set()
        self._progressive_new_rows_added = False
        self._sync_library_scan_interaction_lock(busy=False)
        self._ensure_clip_health_cache()

        self._progressive_seeded_keys = self._seed_progressive_clips_from_cache(library_roots)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

        from steempeg.ui.library.progressive_clips_discover import (
            ProgressiveClipsDiscoverWorker,
        )

        worker = ProgressiveClipsDiscoverWorker(
            library_roots,
            getattr(self, "cache_dir", "") or "",
            getattr(self, "_clip_health_cache", {}) or {},
            getattr(self, "game_names_cache", {}) or {},
            prefer_session=True,
            parent=getattr(self, "ui", None),
        )
        self._progressive_clips_worker = worker
        picker = getattr(self, "folder_picker", None)
        if picker is not None:
            picker.set_busy(True)
        worker.batch_ready.connect(self._on_progressive_clips_batch)
        worker.finished_ok.connect(self._on_progressive_clips_finished)
        worker.discover_failed.connect(self._on_progressive_clips_failed)
        worker.start()
        logging.info("Startup library scan: Progressive (viewport-lazy Clips)")
        return True

    def _on_progressive_clips_batch(self, rows) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        if not rows:
            return
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        grid = getattr(self, "grid_clips", None)
        if table is None:
            return
        root_keys = {
            os.path.normcase(os.path.normpath(root))
            for root in (getattr(self, "clips_folders", None) or [])
            if root
        }
        seeded_keys = getattr(self, "_progressive_seeded_keys", set())
        live_keys = getattr(self, "_progressive_live_keys", None)
        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            start_row = table.rowCount()
            for row in rows:
                if not isinstance(row, ScannedClip):
                    continue
                path = os.path.normcase(os.path.normpath(row.full_path))
                if path in root_keys:
                    continue
                if isinstance(live_keys, set):
                    live_keys.add(path)
                if path in seeded_keys:
                    continue
                self._insert_scanned_clip_row(row)
                self._progressive_new_rows_added = True
            # Hide new non-matches (placeholders only — no ClipCards yet).
            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            if table.rowCount() > start_row and (
                (isinstance(saved, dict) and saved.get("active")) or search_q
            ):
                active = isinstance(saved, dict) and bool(saved.get("active"))
                for r in range(start_row, table.rowCount()):
                    if active and self._library_filter_row_matches(r, saved):
                        continue
                    if not active and self._clip_row_matches_search(r, search_q):
                        continue
                    table.setRowHidden(r, True)
                    g = getattr(self, "grid_clips", None)
                    if g is not None and r < g.count():
                        gitem = g.item(r)
                        if gitem is not None:
                            gitem.setHidden(True)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)
        if table.rowCount() > start_row:
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self._schedule_clips_viewport_refresh(50, keep=True)
            self._schedule_clip_card_edge_sync()

    def _on_progressive_clips_finished(self, total: int) -> None:
        worker = getattr(self, "_progressive_clips_worker", None)
        # Discover may have filled missing health via filesystem assess — persist.
        if worker is not None and isinstance(getattr(worker, "_health_cache", None), dict):
            self._ensure_clip_health_cache()
            self._clip_health_cache.update(worker._health_cache)
            self._save_clip_health_cache()
        self._progressive_clips_worker = None
        self._notify_update_center_library_ready()
        picker = getattr(self, "folder_picker", None)
        if picker is not None:
            picker.set_busy(False)
        seeded_keys = set(getattr(self, "_progressive_seeded_keys", set()) or ())
        live_keys = set(getattr(self, "_progressive_live_keys", set()) or ())
        new_added = bool(getattr(self, "_progressive_new_rows_added", False))
        self._progressive_seeded_keys = set()
        self._progressive_live_keys = set()
        self._progressive_new_rows_added = False

        if not getattr(self, "_clips_progressive_active", False):
            return
        table = getattr(getattr(self, "ui", None), "table_clips", None)
        if table is not None:
            table.horizontalHeader().setSectionsClickable(False)
        if seeded_keys and hasattr(self, "_remove_library_clip_paths_from_ui"):
            stale_keys = seeded_keys - live_keys
            if stale_keys:
                stale_paths = [
                    r.full_path
                    for r in (getattr(self, "_library_clip_rows", None) or [])
                    if os.path.normcase(os.path.normpath(r.full_path)) in stale_keys
                ]
                if not stale_paths and table is not None:
                    for row in range(table.rowCount()):
                        item = table.item(row, 0)
                        p = item.data(Qt.UserRole) if item is not None else None
                        if p and os.path.normcase(os.path.normpath(str(p))) in stale_keys:
                            stale_paths.append(str(p))
                if stale_paths:
                    self._remove_library_clip_paths_from_ui(stale_paths)
        if new_added and hasattr(self, "apply_sorting"):
            self.apply_sorting()
        elif hasattr(self, "fast_sync_grid"):
            self.fast_sync_grid()
        self._purge_inferior_session_siblings()
        # Do NOT call sync_library_filter_view → apply_sorting here — that was the
        # 1–2s post-show hitch. Batches already hid non-matches; light settle only.
        self._progressive_clips_post_settle()
        QTimer.singleShot(50, self.sync_clip_card_edge_roles)
        QTimer.singleShot(200, self.sync_clip_card_edge_roles)
        QTimer.singleShot(5000, self._schedule_clip_duration_backfill)
        if getattr(self, "_startup_library_scan_active", False) and hasattr(
            self, "preload_render_history"
        ):
            self._startup_library_scan_active = False
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self.preload_render_history(announce=False)
        elif hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")
        logging.info("Progressive Clips: %d placeholders ready", int(total or 0))

    def _progressive_clips_post_settle(self) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        from steempeg.ui.startup_trace import startup_span, startup_trace

        # Batches already setRowHidden for non-matches. A full
        # sync_library_filter_view → apply_sorting (takeItem×286 + fast_sync_grid)
        # on the same ticks as first marquee paint was the hard 1–2s hitch —
        # not Screenshots. Only re-assert hide flags + fill the visible shelf.
        startup_trace("progressive_post_settle:begin")
        with startup_span("progressive_post_settle_hide"):
            saved = getattr(self, "saved_filter_state", None)
            search_q = self._search_query_for_scope("clips")
            table = getattr(getattr(self, "ui", None), "table_clips", None)
            if table is not None and (
                (isinstance(saved, dict) and saved.get("active")) or search_q
            ):
                active = isinstance(saved, dict) and bool(saved.get("active"))
                table.setUpdatesEnabled(False)
                try:
                    if active and saved.get("match_none"):
                        for row in range(table.rowCount()):
                            table.setRowHidden(row, True)
                    elif active:
                        for row in range(table.rowCount()):
                            table.setRowHidden(
                                row, not self._library_filter_row_matches(row, saved)
                            )
                    else:
                        for row in range(table.rowCount()):
                            table.setRowHidden(
                                row, not self._clip_row_matches_search(row, search_q)
                            )
                finally:
                    table.setUpdatesEnabled(True)
            if hasattr(self, "_sync_progressive_grid_filter_visibility"):
                self._sync_progressive_grid_filter_visibility()
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            if hasattr(self, "sync_filter_pill_badge"):
                self.sync_filter_pill_badge()
        QTimer.singleShot(0, self._sync_library_scrollbars)
        QTimer.singleShot(2000, self._persist_clips_library_snapshot)
        QTimer.singleShot(80, self._schedule_clip_card_edge_sync)
        # One rematerialize — the old 0+120ms double pass fought marquees.
        self._schedule_clips_viewport_refresh(0)
        QTimer.singleShot(500, self._schedule_clip_duration_backfill)
        startup_trace("progressive_post_settle:scheduled")

    def _on_progressive_clips_failed(self, message: str) -> None:
        if getattr(getattr(self, "_startup_measurement", None), "result", True) is None:
            self._startup_metrics_failed = True
        self._progressive_clips_worker = None
        self._progressive_seeded_keys = set()
        self._progressive_live_keys = set()
        self._progressive_new_rows_added = False
        self._notify_update_center_library_ready()
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "set_busy"):
            try:
                picker.set_busy(False)
            except RuntimeError:
                pass
        logging.warning("Progressive Clips discover failed: %s", message)
        if getattr(self, "_startup_library_scan_active", False):
            self._startup_library_scan_active = False
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

    def _on_clips_scroll(self, *_args) -> None:
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        self._schedule_clip_card_edge_sync()
        grid = self.grid_clips
        offset = grid.verticalOffset()
        previous = self._clips_scroll_offset
        self._clips_scroll_offset = offset
        if not getattr(self, "_clips_progressive_active", False):
            return
        was_scrolling = bool(getattr(self, "_clips_scroll_active", False))
        self._prune_offscreen_clip_reveals(grid)
        if not was_scrolling:
            self._card_fade_burst = (0.0, 0)
        bar = grid.verticalScrollBar()
        if (grid.isVisible() and not getattr(self, "_clips_scan_active", False)
                and (bar.isSliderDown() or self._clips_viewport_resize_filter.wheel_input.isActive())):
            start = min(previous, offset)
            end = max(previous, offset) + grid.viewport().height()
            ranges = self._clips_traversed_ranges
            if ranges and start <= ranges[-1][1] and end >= ranges[-1][0]:
                lo, hi = ranges[-1]
                ranges[-1] = (min(start, lo), max(end, hi))
            else:
                ranges.append((start, end))
        self._clips_scroll_active = True
        self._clips_scroll_direction = 1 if offset > previous else -1
        self._clips_posters().postpone_visited()
        self._clips_last_scroll_input = time.monotonic()
        timer = getattr(self, "_clips_viewport_timer", None)
        if timer is not None:
            timer.start()
        self._schedule_clips_viewport_refresh(_CLIP_VIEWPORT_SCROLL_MS, keep=True)
        self._schedule_clips_idle_fill()

    def _clips_on_scroll_idle(self) -> None:
        self._clips_scroll_active = False
        self._prune_offscreen_clip_reveals(getattr(self, "grid_clips", None))
        self._clips_viewport_timer.stop()
        self._schedule_clips_viewport_refresh(0)

    def _prune_offscreen_clip_reveals(self, grid) -> None:
        """Finish reveals scrolled off-screen; keep visible fades smooth during wheel ticks."""
        revealing = getattr(self, "_clips_revealing_thumbnails", None)
        if not revealing:
            return
        if grid is None:
            revealing.clear()
            return
        vp = grid.viewport()
        vp_rect = vp.rect() if vp is not None else QRect()
        for card in list(revealing):
            try:
                still_running = card.is_revealing()
                on_screen = card.isVisible() and vp_rect.intersects(card.geometry())
            except RuntimeError:
                revealing.discard(card)
                continue
            if not still_running:
                revealing.discard(card)
            elif not on_screen:
                card.finish_reveals()
                revealing.discard(card)

    def _reset_clips_seen(self) -> None:
        self._clips_seen_pending = {}
        self._clips_poster_indexes = {}
        self._clips_last_painted_view = None
        self._clips_traversed_ranges = []
        self._clips_revealing_thumbnails = WeakSet()
        self._clips_scroll_offset = 0
        self._clips_scroll_direction = 1
        self._clips_last_scroll_input = 0.0

    def _remember_painted_clips(self) -> None:
        if (not getattr(self, "_clips_progressive_active", False)
                or getattr(self, "_clips_scan_active", False)):
            return
        grid = self.grid_clips
        # Remember the actual endpoints, including jumps and programmatic scrolls.
        view = (grid.verticalScrollBar().value(), grid.viewport().size(), grid.count())
        if view == self._clips_last_painted_view:
            return
        self._clips_last_painted_view = view
        self._queue_clips_seen(self._clips_visible_items())
        self._schedule_clips_idle_fill()

    def _queue_clips_traversed(self, grid) -> None:
        ranges = self._clips_traversed_ranges
        if not ranges:
            return
        offset = grid.verticalOffset()
        width = grid.viewport().width()
        # Map content ranges to the current viewport, even if Qt never painted
        # an intermediate position during a fast wheel or thumb gesture.
        areas = [QRect(0, lo - offset, width, hi - lo) for lo, hi in ranges]
        ranges.clear()
        items = self._clips_visible_items(areas)
        center_y = grid.viewport().rect().center().y()
        items.sort(key=lambda item: abs(grid.visualItemRect(item).center().y() - center_y),
                   reverse=True)
        self._queue_clips_seen(items)

    def _queue_clips_seen(self, items) -> None:
        grid = self.grid_clips
        for item in items:
            if grid.itemWidget(item) is None:
                index = QPersistentModelIndex(grid.indexFromItem(item))
                self._clips_seen_pending.pop(index, None)
                self._clips_seen_pending[index] = None
        self._clips_posters().visit(self._clips_missing_poster_paths(items))

    def _clips_missing_poster_paths(self, items) -> list[str]:
        grid = self.grid_clips
        table = self.ui.table_clips
        paths = []
        for item in items:
            card = grid.itemWidget(item)
            if card is not None and card.has_thumbnail():
                continue
            path = self._clip_key(item.data(Qt.UserRole + 1))
            row = self._table_row_for_grid_item(item)
            title = table.item(row, 0) if row >= 0 else None
            if (path and title is not None
                    and self._row_display_health_level(title) != health.ClipHealth.DEAD.value):
                paths.append(path)
        return paths

    def _stop_clips_idle_fill(self) -> None:
        timer = getattr(self, "_clips_idle_fill_timer", None)
        if timer is not None:
            timer.stop()

    def _schedule_clips_idle_fill(self, delay_ms: int | None = None) -> None:
        """Materialize visited ClipCards between input and viewport updates."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        if not (getattr(self, "_clips_seen_pending", None)
                or getattr(self, "_clips_traversed_ranges", None)):
            return
        # The visible shelf is still waiting for the real pane. A drip here is
        # the "six cards, then the rest a second later" startup.
        if getattr(self, "_clips_startup_fill_pending", False):
            return
        delay = _CLIP_IDLE_FILL_GAP_MS if delay_ms is None else max(0, int(delay_ms))
        timer = getattr(self, "_clips_idle_fill_timer", None)
        if timer is None:
            grid = getattr(self, "grid_clips", None)
            if grid is None:
                return
            timer = QTimer(grid)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clips_idle_fill_tick)
            self._clips_idle_fill_timer = timer
        if not timer.isActive():
            timer.start(delay)

    def _clips_idle_fill_tick(self) -> None:
        if not getattr(self, "_clips_progressive_active", False):
            return
        if getattr(self, "_clips_scroll_active", False):
            # The viewport refresh on scroll-idle will re-arm this work.
            return
        if getattr(self, "_clips_scan_active", False):
            # Lazy Refresh still inserting — finalize's viewport pass re-arms this.
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        now = time.monotonic()
        if (now < getattr(self, "_clips_selection_priority_until", 0.0)
                or now - self._clips_last_scroll_input < _CLIP_IDLE_FILL_INPUT_GRACE_S):
            self._schedule_clips_idle_fill()
            return
        self._queue_clips_traversed(grid)
        while self._clips_seen_pending:
            index, _ = self._clips_seen_pending.popitem()
            item = grid.item(index.row()) if index.isValid() else None
            if item is None or item.isHidden() or grid.itemWidget(item) is not None:
                continue
            started = time.perf_counter()
            self._materialize_clip_grid_item(item)
            # Give slower machines more time to process input between cards.
            gap = max(_CLIP_IDLE_FILL_GAP_MS, round((time.perf_counter() - started) * 2000))
            self._schedule_clips_idle_fill(delay_ms=gap)
            break

    def _schedule_clips_viewport_refresh(self, delay_ms: int = 0, *, keep: bool = False) -> None:
        """Queue a viewport fill. ``keep`` leaves an armed timer alone.

        This timer only builds ClipCards. The scroll-idle timer is a different
        one: scan inserts change the scrollbar every batch, and that path used
        to restart the fill forever, so the first screen waited until reading
        paused.
        """
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        timer = getattr(self, "_clips_viewport_refresh_timer", None)
        if timer is None:
            parent = grid if grid is not None else getattr(self, "ui", None)
            timer = QTimer(parent)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clips_refresh_viewport)
            self._clips_viewport_refresh_timer = timer
        if keep and timer.isActive():
            return
        timer.start(1 if delay_ms <= 0 else int(delay_ms))

    def _clips_first_screen_filled(self) -> bool:
        """Use exactly the same shelf capacity as the viewport materializer."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return True
        slots = self._clips_shelf_capacity()
        if slots <= 0:
            return False
        items = self._clips_shelf_items(slots)
        return len(items) == slots and all(grid.itemWidget(item) is not None for item in items)

    def _clips_note_pane_shown(self) -> None:
        """The clips grid just became visible — measure again, don't drip."""
        if not getattr(self, "_clips_progressive_active", False):
            return
        self._clips_fit_seen_height = None
        self._clips_startup_fill_pending = True
        self._clips_fit_retries = 0
        self._clips_scroll_active = False
        self._stop_clips_idle_fill()
        self._schedule_clips_viewport_refresh(0)

    def _clips_card_area_size(self, grid) -> tuple[int, int]:
        """Width and height of the pane that actually shows ClipCards.

        ``viewport()`` stays about three rows (six cards at two columns) while
        the window is already open. The clips page and the stack have the
        column the user is looking at.
        """
        hosts = [grid]
        vp = grid.viewport()
        if vp is not None:
            hosts.append(vp)
        for name in ("clips_page", "library_stack"):
            host = getattr(self, name, None)
            if host is not None:
                hosts.append(host)
        width = 0
        height = 0
        for host in hosts:
            try:
                width = max(width, int(host.width()))
                height = max(height, int(host.height()))
            except RuntimeError:
                continue
        # The list widget is still the short hidden stub when the shell has
        # already been sized to the work area. Eight cards was that stub
        # (four rows). The other four waited until a later resize. The card
        # column is the window minus the title, the tab row and the sort row.
        ui = getattr(self, "ui", None)
        if ui is not None:
            try:
                win_h = int(ui.height())
            except RuntimeError:
                win_h = 0
            if win_h >= 700:
                column = win_h - 180
                if column > height:
                    height = column
            panel = getattr(ui, "left_panel", None)
            if panel is not None:
                try:
                    width = max(width, int(panel.width()))
                except RuntimeError:
                    pass
        return width, height

    def _clips_shelf_capacity(self) -> int:
        """How many cards the current viewport can hold. 0 when it has no size yet."""
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return 0
        width, height = self._clips_card_area_size(grid)
        if width < 80 or height < 80:
            return 0
        spacing = max(0, int(grid.spacing()))
        cell_w = max(1, _clips_card_cell_size(self).width())
        cols = max(1, (width + spacing) // (cell_w + spacing))
        cell_h = max(1, _clips_card_cell_size(self).height() + spacing)
        # Include any partially visible bottom row so peeking cards at the fold
        # are pre-materialized before ShowWindow instead of popping in live.
        rows = max(1, (height + cell_h - 1) // cell_h)
        return cols * rows

    def _clips_fitted_slot_count(self) -> int:
        """Number of existing items that fit the shared first-screen capacity."""
        grid = getattr(self, "grid_clips", None)
        return min(grid.count(), self._clips_shelf_capacity()) if grid is not None else 0

    def _clips_shelf_items(self, slots: int) -> list:
        """Placeholders that belong on the current screen.

        At the top of the grid, visualRect under-counts until the window is
        mapped, so the first ``slots`` cards are taken in order. Once the user
        has scrolled, the laid-out rects are the ones on screen.
        """
        grid = getattr(self, "grid_clips", None)
        if grid is None or slots <= 0:
            return []
        bar = grid.verticalScrollBar()
        # Startup scrollbar range changes are not a user scroll. The first
        # `slots` cards are the ones the pane will show once it is mapped.
        if (
            bar is not None
            and int(bar.value()) > 0
            and not getattr(self, "_clips_startup_fill_pending", False)
        ):
            return self._clips_visible_items()
        out = []
        for i in range(grid.count()):
            if len(out) >= slots:
                break
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            out.append(item)
        return out

    def _clips_visible_items(self, areas: list[QRect] | None = None) -> list:
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return []
        vp = grid.viewport()
        if vp is None:
            return []
        primary, *other = [vp.rect()] if areas is None else areas
        out = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None or item.isHidden():
                continue
            idx = grid.indexFromItem(item)
            if not idx.isValid():
                continue
            rect = grid.visualRect(idx)
            if primary.intersects(rect) or any(area.intersects(rect) for area in other):
                out.append(item)
        return out

    def _materialize_clip_grid_item(self, item) -> ClipCard | None:
        card = self._attach_clip_card_to_grid_item(item)
        if (card is None or not getattr(self, "_clips_progressive_active", False)
                or getattr(self, "_clips_scan_active", False)):
            return card
        key = self._grid_item_clip_key(item)
        if key:
            grid = self.grid_clips
            self._clips_poster_indexes[key] = QPersistentModelIndex(grid.indexFromItem(item))
        if not card.has_thumbnail():
            card.set_unavailable(no_preview=False)
        return card

    def _clips_refresh_viewport(self) -> None:
        """Materialize visible ClipCards and keep them for later visits.

        Quick keeps every ClipCard for the session. Progressive used to evict
        off-screen widgets under a live-cap; fast scroll then looked like a
        reprinting press. Once printed, cards stay.
        """
        startup = bool(getattr(self, "_clips_startup_fill_pending", False))
        scrolling = bool(getattr(self, "_clips_scroll_active", False))
        if not getattr(self, "_clips_progressive_active", False):
            return
        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        if getattr(self, "_library_panel_mode", "clips") != "clips":
            if not grid.isVisible():
                return
        if time.monotonic() < getattr(self, "_clips_selection_priority_until", 0.0):
            self._schedule_clips_viewport_refresh(_CLIP_VIEWPORT_SCROLL_MS, keep=True)
            return
        window = getattr(self, "ui", None)
        window_up = window is not None and window.isVisible()
        vp = grid.viewport()
        if window_up:
            try:
                grid.executeDelayedItemsLayout()
            except Exception:
                pass
        height = int(vp.height()) if vp is not None else 0
        area_w, area_h = self._clips_card_area_size(grid)
        if area_h > height:
            height = area_h
        # Do not wait for the window to be mapped. The six fast cards were
        # built from the short list while it was still hidden. Refusing that
        # until ShowWindow, and relaying the whole grid on every incoming
        # batch, left the shelf blank for several seconds.
        if height < 80:
            if startup or getattr(self, "_clips_scan_active", False):
                QTimer.singleShot(16, self._clips_refresh_viewport)
            return

        slots = self._clips_fitted_slot_count()
        if slots <= 0:
            if startup:
                retries = int(getattr(self, "_clips_fit_retries", 0)) + 1
                self._clips_fit_retries = retries
                if retries <= 40:
                    QTimer.singleShot(50, self._clips_refresh_viewport)
            return
        scan_active = getattr(self, "_clips_scan_active", False)
        buffer_items = []
        if scan_active or not grid.isVisible():
            items = self._clips_shelf_items(slots)
        else:
            items = self._clips_visible_items()
            view = vp.rect()
            row_height = _clips_card_cell_size(self).height() + grid.spacing()
            direction = getattr(self, "_clips_scroll_direction", 1)
            ahead_y = (view.bottom() + 1) if direction > 0 else (view.top() - 3 * row_height)
            ahead_poster_rect = QRect(0, ahead_y, view.width(), 3 * row_height)
            behind_y = (view.top() - row_height) if direction > 0 else (view.bottom() + 1)
            behind_rect = QRect(0, behind_y, view.width(), row_height)
            visible_ids = {id(it) for it in items}
            nearby = [
                it
                for it in self._clips_visible_items([ahead_poster_rect, behind_rect])
                if id(it) not in visible_ids
            ]
            if not getattr(self, "_clips_eager_cards_pending", False):
                self._clips_posters().set_view(
                    self._clips_missing_poster_paths(items),
                    self._clips_missing_poster_paths(nearby),
                )
            if not startup and row_height > 0:
                ahead_card_y = (
                    (view.bottom() + 1) if direction > 0 else (view.top() - 2 * row_height)
                )
                ahead_card_rect = QRect(0, ahead_card_y, view.width(), 2 * row_height)
                ahead_cards = []
                behind_cards = []
                for it in nearby:
                    idx = grid.indexFromItem(it)
                    if not idx.isValid():
                        continue
                    rect = grid.visualRect(idx)
                    if ahead_card_rect.intersects(rect):
                        ahead_cards.append(it)
                    elif behind_rect.intersects(rect):
                        behind_cards.append(it)
                buffer_items = ahead_cards + behind_cards
        pending = [item for item in items if grid.itemWidget(item) is None] + [
            item for item in buffer_items if grid.itemWidget(item) is None
        ]
        deadline = time.perf_counter() + _CLIP_VIEWPORT_BUDGET_S
        built = False
        for item in pending:
            if built and time.perf_counter() >= deadline:
                delay = _CLIP_VIEWPORT_SCROLL_MS if scrolling else _CLIP_VIEWPORT_GAP_MS
                self._schedule_clips_viewport_refresh(delay, keep=True)
                return
            self._materialize_clip_grid_item(item)
            built = True

        if startup:
            self._clips_startup_fill_pending = False
            self._clips_fit_retries = 0
            shown = 0
            for item in self._clips_shelf_items(slots):
                if item is not None and grid.itemWidget(item) is not None:
                    shown += 1
            logging.info(
                "Clips shelf: %d cards on the fitted pane (viewport %dx%d)",
                shown,
                int(vp.width()) if vp is not None else 0,
                height,
            )
        # visualRect was often 0×0 until this layout pass — shelf flush needs a redo.
        self._schedule_clip_card_edge_sync()
        self._schedule_clips_idle_fill()

    def restore_clips_from_session_cache(
        self,
        *,
        append_new: bool = True,
        require_exists: bool = False,
    ) -> bool:
        """Skip / Smart Launch: paint last session JSON immediately.

        No deep library walk and no ffprobe. ``require_exists`` drops rows whose
        folders are gone (Smart Launch when the fingerprint changed). Duration /
        new-clip top-ups happen silently afterward when ``append_new``.
        """
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return False

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = list(getattr(self, "clips_folders", None) or [])
        if not library_roots:
            return False

        # JSON first — Smart Launch may optionally recheck existence per row.
        clips = clips_from_library_cache(
            getattr(self, "cache_dir", None),
            library_roots=library_roots,
            require_exists=bool(require_exists),
        )
        if not clips:
            # Seed is a no-I/O Skip fallback. Smart Launch (changed) must not
            # resurrect health-cache ghosts — fall through to Quick instead.
            if require_exists:
                return False
            self._ensure_clip_health_cache()
            clips = seed_clips_from_health_cache(
                getattr(self, "cache_dir", None),
                library_roots=library_roots,
                health_cache=getattr(self, "_clip_health_cache", {}) or {},
                game_names_cache=getattr(self, "game_names_cache", {}) or {},
            )
        if not clips:
            return False

        self._stop_library_scan()
        self._stop_progressive_clips_discover()
        self._stop_clips_idle_fill()
        self._stop_clip_poster_backfill()
        self._stop_clip_duration_backfill()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = False
        self._scan_snapshot_restore = True
        self._clips_progressive_active = False
        self._clip_live_paths = set()
        self._snapshot_append_new_after = bool(append_new)
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        self._clips_visual_selected_rows = set()
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()

        table = self.ui.table_clips
        grid = getattr(self, "grid_clips", None)
        table.setSortingEnabled(False)
        table.setRowCount(0)
        if grid is not None:
            self._grid_anchor_item = None
            self._grid_anchor_index = -1
            grid.clear()

        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        self._clips_scan_active = False
        self._sync_library_scan_interaction_lock(busy=False)

        table.setUpdatesEnabled(False)
        if grid is not None:
            grid.setUpdatesEnabled(False)
        try:
            for row in clips:
                self._insert_scanned_clip_row(row)
        finally:
            table.setUpdatesEnabled(True)
            if grid is not None:
                grid.setUpdatesEnabled(True)

        table.setSortingEnabled(False)
        table.horizontalHeader().setSectionsClickable(False)
        if hasattr(self, "fast_sync_grid"):
            self.fast_sync_grid()
        # Snapshot may still hold FG+CLIP pairs from older quiet appends.
        self._purge_inferior_session_siblings()

        self._scan_snapshot_restore = False
        want_append = bool(getattr(self, "_snapshot_append_new_after", False))
        self._snapshot_append_new_after = False

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()

        if getattr(self, "_startup_library_scan_active", False) and hasattr(
            self, "preload_render_history"
        ):
            self._startup_library_scan_active = False
            # Quiet — Skip/Smart already shows Ready; announcing "Loading render history…"
            # made startup feel like another 1–3s prepare after the window opened.
            self.preload_render_history(announce=False)
        elif hasattr(self, "update_status_indicator"):
            self.update_status_indicator("Ready", "ready")

        if hasattr(self, "sync_library_filter_view"):
            self.sync_library_filter_view()

        QTimer.singleShot(0, self._sync_library_scrollbars)
        logging.info(
            "Library snapshot: painted %d clips (append_new=%s, require_exists=%s)",
            len(clips),
            want_append,
            bool(require_exists),
        )

        # Snapshot rewrite is not needed before first paint — defer off the
        # critical path (same for duration / poster top-ups below).
        QTimer.singleShot(1500, self._persist_clips_library_snapshot)

        # Skip initially uses local path-keyed posters. Steam thumbnails and older
        # mtime-keyed posters are recovered after the shell can paint and respond.
        generation = self._scan_generation
        QTimer.singleShot(
            350,
            lambda: self._schedule_clip_poster_backfill(include_hidden=True)
            if generation == self._scan_generation else None,
        )
        if want_append:
            QTimer.singleShot(2500, self._append_new_clips_only)
        return True

    def _stop_clip_duration_backfill(self) -> None:
        worker = getattr(self, "_clip_duration_worker", None)
        if worker is None:
            return
        if worker.isRunning():
            worker.requestInterruption()
            worker.wait(3000)
        self._clip_duration_worker = None

    def _schedule_clip_duration_backfill(self, *, live_only: bool | None = None) -> None:
        """Fill missing durations from MPD (Progressive: live cards first)."""
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return
        worker = getattr(self, "_clip_duration_worker", None)
        if worker is not None and worker.isRunning():
            if live_only is False:
                self._clip_duration_full_pass_pending = True
            return
        self._stop_clip_duration_backfill()
        if live_only is None:
            live_only = bool(getattr(self, "_clips_progressive_active", False))
        table = self.ui.table_clips
        paths: list[str] = []
        seen: set[str] = set()
        live = getattr(self, "_clip_live_paths", None)
        live_keys = live if isinstance(live, set) else set()
        for row in range(table.rowCount()):
            if live_only and table.isRowHidden(row):
                continue
            name_item = table.item(row, 0)
            dur_item = table.item(row, 3)
            if name_item is None:
                continue
            path = name_item.data(Qt.UserRole)
            dur = (dur_item.text() if dur_item else "").strip()
            if not path:
                continue
            if dur and dur not in ("--:--", "—", "--"):
                continue
            key = os.path.normcase(os.path.normpath(str(path)))
            if key in seen:
                continue
            if live_only and live_keys and key not in live_keys:
                continue
            seen.add(key)
            paths.append(str(path))
        if not live_only:
            paths = self._prioritize_live_clip_paths(paths)
        if not paths:
            return

        worker = ClipDurationBackfillWorker(paths, parent=self.ui)
        self._clip_duration_worker = worker
        worker.duration_ready.connect(self._on_clip_duration_ready)
        worker.finished_backfill.connect(self._on_clip_duration_backfill_finished)
        worker.failed.connect(
            lambda msg: logging.warning("Duration backfill failed: %s", msg)
        )
        worker.start()

    def _on_clip_duration_ready(self, clip_path: str, duration_str: str) -> None:
        from steempeg.services.new_clip_trace import trace

        trace(clip_path, "duration-backfill-received", duration=duration_str)
        if not hasattr(self, "ui") or not hasattr(self.ui, "table_clips"):
            return
        norm = os.path.normpath(clip_path)
        table = self.ui.table_clips
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            if name_item is None:
                continue
            path = name_item.data(Qt.UserRole)
            if not path or os.path.normpath(str(path)) != norm:
                continue
            dur_item = table.item(row, 3)
            if dur_item is None:
                dur_item = QTableWidgetItem()
                dur_item.setTextAlignment(Qt.AlignCenter | Qt.AlignVCenter)
                table.setItem(row, 3, dur_item)
            dur_item.setText(duration_str)

            for stored in getattr(self, "_library_clip_rows", None) or []:
                if os.path.normpath(stored.full_path) == norm:
                    stored.duration_str = duration_str
                    break

            date_item = table.item(row, 2)
            date_raw = date_item.text() if date_item else ""
            title = (name_item.text() or "").strip()
            footer = self._clip_card_footer_text(title, date_raw, duration_str)
            if hasattr(self, "grid_clips"):
                for i in range(self.grid_clips.count()):
                    gitem = self.grid_clips.item(i)
                    if gitem is None:
                        continue
                    if os.path.normpath(str(gitem.data(Qt.UserRole + 1) or "")) != norm:
                        continue
                    card = self.grid_clips.itemWidget(gitem)
                    if card is not None and hasattr(card, "set_date_footer"):
                        card.set_date_footer(footer)
                        trace(clip_path, "duration-card-updated", date=date_raw,
                              duration=duration_str, footer_input=footer,
                              footer_label=card.date_lbl.text())
                    break
            break

    def _on_clip_duration_backfill_finished(self, updated: int) -> None:
        self._clip_duration_worker = None
        if updated:
            self._persist_clips_library_snapshot()
            logging.info("Filled %d clip duration(s) from MPD", updated)
        if getattr(self, "_clip_duration_full_pass_pending", False):
            self._clip_duration_full_pass_pending = False
            QTimer.singleShot(0, lambda: self._schedule_clip_duration_backfill(live_only=False))
            return
        # One Progressive follow-up over the rest of the filtered shelf.
        if (
            getattr(self, "_clips_progressive_active", False)
            and not getattr(self, "_clip_duration_did_full_pass", False)
        ):
            self._clip_duration_did_full_pass = True
            QTimer.singleShot(
                900,
                lambda: self._schedule_clip_duration_backfill(live_only=False),
            )

    def _append_new_clips_only(self) -> None:
        """Quiet Skip follow-up: discover folders and parse only paths not already listed."""
        if getattr(self, "_clips_scan_active", False):
            return
        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()
        library_roots = [
            f for f in (getattr(self, "clips_folders", None) or []) if f and os.path.exists(f)
        ]
        if not library_roots:
            return

        known = {
            os.path.normpath(r.full_path)
            for r in (getattr(self, "_library_clip_rows", None) or [])
        }
        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        generation = self._scan_generation
        self._ensure_clip_health_cache()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = True
        self._scan_snapshot_restore = False
        self._clips_scan_active = True
        # Do not lock the whole UI for a quiet top-up.
        self._sync_library_scan_interaction_lock(busy=False)

        worker = LibraryScanWorker(
            library_roots,
            self.cache_dir,
            self._clip_health_cache,
            self.game_names_cache,
            fast=True,
            from_cache=False,
            known_paths=known,
            parent=self.ui,
        )
        self._library_scan_worker = worker
        worker.discovering.connect(
            lambda total: self._on_scan_discovering(total, generation)
        )
        worker.clip_ready.connect(
            lambda row, index, total: self._on_scan_clip_ready(
                row, index, total, generation
            )
        )
        worker.finished_scan.connect(
            lambda stats: self._on_scan_finished(stats, generation, False)
        )
        worker.scan_error.connect(
            lambda msg: self._on_scan_error(msg, generation)
        )
        worker.start()

    def scan_clips(
        self,
        announce_duplicates: bool = False,
        *,
        fast: bool = True,
        from_cache: bool = False,
        lazy_cards: bool = False,
    ):
        """Scan library roots on a background thread with live progress in the status bar.

        fast=True skips ffprobe during health checks only. Game names and icons are
        still fetched from Steam when missing from cache (first launch, new app id).
        Use Refresh ▾ → Re-check clip health for a full ffprobe pass.

        from_cache=True rebuilds rows from clip_health_cache paths (seed when no
        session snapshot exists yet). Prefer ``restore_clips_from_session_cache``
        for Settings → Skip.

        Full/Quick scans prepare every ClipCard in small GUI batches before
        finishing. lazy_cards=True keeps viewport-only cards after discovery.
        """
        if not hasattr(self.ui, "table_clips"):
            return

        self._stop_library_scan()
        self._scan_deferred_grid_rows = None
        self._stop_progressive_clips_discover()
        self._stop_clips_idle_fill()
        self._stop_clip_poster_backfill()
        self._stop_clip_duration_backfill()
        self._scan_pending_rows = []
        self._scan_flush_scheduled = False
        self._scan_total = 0
        self._scan_inserted = 0
        self._scan_finalize_pending = None
        self._scan_append_new_only = False
        self._scan_snapshot_restore = False
        self._release_clips_grid_updates()
        self._clips_eager_cards_pending = not lazy_cards
        self._scan_eager_card_cursor = None
        # All scans keep only the first screen active while rows arrive. Eager
        # Full/Quick then populate every slot before Ready; only lazy scans keep
        # their viewport policy afterwards.
        self._clips_progressive_active = True
        self._clips_refresh_lazy = True
        self._ensure_clips_viewport_lazy_hooks()
        self._clips_scroll_active = False
        self._clip_duration_did_full_pass = False
        self._clip_live_paths = set()
        self._library_clip_rows = []
        self._saved_clips_selection_path = ""
        self._preview_clip_path = None
        if hasattr(self, "_clear_clips_selection_visual"):
            self._clear_clips_selection_visual()
        self.ui.table_clips.setSortingEnabled(False)
        self.ui.table_clips.setRowCount(0)

        if hasattr(self, "grid_clips"):
            self._grid_anchor_item = None
            self._grid_anchor_index = -1
            if hasattr(self, "stop_clip_card_hover_preview"):
                self.stop_clip_card_hover_preview()
            self.grid_clips.clear()

        self._sync_library_scrollbars(force_hide=True)

        if not getattr(self, "clips_folders", None):
            self._load_clips_folders_from_settings()

        library_roots = [f for f in self.clips_folders if f and os.path.exists(f)]
        if not library_roots:
            if hasattr(self, "_update_library_count_label"):
                self._update_library_count_label()
            self._clips_scan_active = False
            self._sync_library_scan_interaction_lock(busy=False)
            if hasattr(self, "update_status_indicator"):
                self.update_status_indicator("Ready", "ready")
            self._sync_library_scrollbars()
            self._maybe_start_deferred_rendered_scan()
            return

        self._scan_generation = getattr(self, "_scan_generation", 0) + 1
        generation = self._scan_generation
        self._ensure_clip_health_cache()
        self._clips_scan_active = True
        self._sync_library_scan_interaction_lock(busy=True)

        if hasattr(self, "_update_library_count_label"):
            self._update_library_count_label()
        if hasattr(self, "update_status_indicator"):
            if from_cache:
                self.update_status_indicator(
                    "Restoring clips from cache…", "busy", scan_phase="search"
                )
            else:
                self.update_status_indicator(
                    "Searching for clips…", "busy", scan_phase="search"
                )

        worker = LibraryScanWorker(
            library_roots,
            self.cache_dir,
            self._clip_health_cache,
            self.game_names_cache,
            fast=fast,
            from_cache=from_cache,
            parent=self.ui,
        )
        self._library_scan_worker = worker
        worker.discovering.connect(
            lambda total: self._on_scan_discovering(total, generation)
        )
        worker.clip_ready.connect(
            lambda row, index, total: self._on_scan_clip_ready(row, index, total, generation)
        )
        worker.finished_scan.connect(
            lambda stats: self._on_scan_finished(stats, generation, announce_duplicates)
        )
        worker.scan_error.connect(
            lambda msg: self._on_scan_error(msg, generation)
        )
        worker.start()
    
    def get_clip_size_and_duration(
        self, clip_path, mpd_content, *, measure_size: bool = True,
        update_playback_duration: bool = True,
    ):
        # Duration from XML is cheap; full folder walks block clip-open on long recordings.
        if measure_size:
            size_mb = discovery.folder_size_bytes(clip_path) / (1024 * 1024)
            size_str = f"{size_mb / 1024:.2f} GB" if size_mb >= 1000 else f"{size_mb:.1f} MB"
        else:
            size_str = "…"

        # duration: the parsing lives in mpd.py now, the display formatting stays here
        seconds = mpd.parse_duration_seconds(mpd_content)
        if seconds is None:
            duration_str = "Unknown"
        else:
            # show H:MM:SS when it is over an hour, otherwise just MM:SS
            total = int(seconds)
            h, m, s = total // 3600, (total % 3600) // 60, total % 60
            duration_str = f"{h}:{m:02d}:{s:02d}" if h > 0 else f"{m:02d}:{s:02d}"

        if update_playback_duration:
            self.current_clip_duration_sec = seconds if seconds is not None else 0.0
            self.current_clip_duration_str = duration_str
        return size_str, duration_str

    def _schedule_clip_folder_size_label(self, clip_path: str) -> None:
        """Measure folder size off the UI thread (can walk thousands of chunks)."""
        if not clip_path:
            return
        self._clip_size_label_gen = getattr(self, "_clip_size_label_gen", 0) + 1
        gen = self._clip_size_label_gen
        import threading

        def _worker():
            try:
                size_mb = discovery.folder_size_bytes(clip_path) / (1024 * 1024)
            except OSError:
                return
            size_str = (
                f"{size_mb / 1024:.2f} GB" if size_mb >= 1000 else f"{size_mb:.1f} MB"
            )
            # Context ``self`` (main thread) — bare singleShot from this worker
            # would run the label update on the wrong thread and never paint.
            QTimer.singleShot(
                0,
                self,
                lambda g=gen, p=clip_path, s=size_str: self._apply_clip_folder_size_str(
                    g, p, s
                ),
            )

        threading.Thread(
            target=_worker, name="steempeg-clip-size", daemon=True
        ).start()

    def _apply_clip_folder_size_str(self, gen: int, clip_path: str, size_str: str) -> None:
        if gen != getattr(self, "_clip_size_label_gen", 0):
            return
        want = (
            self._norm_clip_path_key(clip_path)
            if hasattr(self, "_norm_clip_path_key")
            else os.path.normpath(clip_path)
        )
        active = self._render_settings_clip_path() or getattr(
            self, "_last_export_clip_path", None
        )
        active_key = (
            self._norm_clip_path_key(active)
            if active and hasattr(self, "_norm_clip_path_key")
            else (os.path.normpath(active) if active else "")
        )
        if want and active_key and want != active_key:
            return
        if hasattr(self.ui, "label_size"):
            self.ui.label_size.setText(f"Size: {size_str}")
    

    

    def on_grid_selection_changed(self):
        """Qt signal fallback — custom card clicks publish selection manually."""
        if getattr(self, '_grid_select_in_progress', False):
            return
        self._publish_grid_selection()

    def build_netflix_grid(self):
        """ Transforms rows from a hidden table into vibrant cards. """
        if not hasattr(self, 'grid_clips') or not hasattr(self.ui, 'table_clips'):
            return

        # Items get destroyed below — drop the stale Shift anchor or range-select breaks.
        self._grid_anchor_item = None
        self._grid_anchor_index = -1
        self._clips_visual_selected_rows = set()
        if hasattr(self, "stop_clip_card_hover_preview"):
            self.stop_clip_card_hover_preview()
        self.grid_clips.clear()

        for row in range(self.ui.table_clips.rowCount()):
            self._append_grid_card_for_row(row)

        # Progressive mode only plants empty placeholders — rematerialize the
        # viewport or a mid-session rebuild (e.g. DEAD→Cured) leaves the grid blank
        # until the user hits Refresh.
        if getattr(self, "_clips_progressive_active", False):
            self._clips_scroll_active = False
            self._clip_live_paths = set()
            try:
                self.grid_clips.doItemsLayout()
            except Exception:
                pass
            # One rematerialize after layout — not a 0/50ms/warm triple.
            QTimer.singleShot(0, self._clips_refresh_viewport)

    def _filter_popup_floor_y(self, menu_y: int) -> int:
        """Bottom Y the filter popup may grow down to (global coords).

        Desktop keeps Refresh in the footer mega-pill → that Y is the floor.
        Portable mounts Refresh into the *top* toolbar next to the filter pill,
        so using Refresh there would leave ~0px for Games and force the cramped
        mobile-looking popup. Fall back to the Clips Manager panel / window bottom.
        """
        candidates: list[int] = []

        refresh = getattr(self, "btn_refresh", None)
        if refresh is not None:
            try:
                ry = refresh.mapToGlobal(QPoint(0, 0)).y()
                # Only treat Refresh as the floor when it sits clearly below the popup.
                if ry > menu_y + 80:
                    candidates.append(ry)
            except RuntimeError:
                pass

        footer = getattr(self, "_footer_mega_pill", None)
        if footer is not None:
            try:
                if footer.isVisible():
                    fy = footer.mapToGlobal(QPoint(0, 0)).y()
                    if fy > menu_y + 40:
                        candidates.append(fy)
            except RuntimeError:
                pass

        panel = getattr(getattr(self, "ui", None), "left_panel", None)
        if panel is not None:
            try:
                br = panel.mapToGlobal(QPoint(0, panel.height()))
                if br.y() > menu_y + 40:
                    candidates.append(br.y())
            except RuntimeError:
                pass

        if candidates:
            return min(candidates)

        # Last resort: window that hosts the filter pill (sheet or main shell).
        host = self.btn_filter_pill.window() if hasattr(self, "btn_filter_pill") else None
        if host is not None:
            try:
                return host.mapToGlobal(QPoint(0, host.height())).y()
            except RuntimeError:
                pass
        return menu_y + 480

    def _filter_menu_density(self):
        """Density from Clips Manager footprint (sheet / left pane), not shell alone."""
        from steempeg.ui.ui_density import COMFORT, density_for_width

        dense = getattr(self, "_ui_density", None)
        panel = getattr(getattr(self, "ui", None), "left_panel", None)
        host = None
        if hasattr(self, "btn_filter_pill") and self.btn_filter_pill is not None:
            try:
                host = self.btn_filter_pill.window()
            except RuntimeError:
                host = None
        width = 0
        for w in (host, panel):
            if w is None:
                continue
            try:
                width = max(width, int(w.width() or 0))
            except RuntimeError:
                pass
        if width <= 0:
            return dense if dense is not None else COMFORT
        local = density_for_width(
            width, widget=host or panel or getattr(self, "ui", None)
        )
        if dense is None:
            return local
        # Roomier of the two — large Choose-a-Clip sheet → desktop filter chrome.
        if getattr(local, "scale", 0.0) >= getattr(dense, "scale", 0.0):
            return local
        return dense

    def _position_filter_menu(self, *, relayout: bool = True):
        """Place + size the filter popup relative to the live widget geometry.

        ``relayout=True`` picks stack vs 3-col. The post-show timer uses
        ``relayout=False`` so only position/ceiling refresh — no mode flash.
        """
        menu = getattr(self, 'filter_menu', None)
        if not menu or not hasattr(self, 'btn_filter_pill'):
            return
        button_bottom_left = self.btn_filter_pill.mapToGlobal(QPoint(0, self.btn_filter_pill.height()))
        menu_y = button_bottom_left.y() + 5

        floor_y = self._filter_popup_floor_y(menu_y)
        avail = max(160, floor_y - menu_y - 8)
        if relayout:
            menu.set_content_max_height(avail, relayout=True)
        # A post-show pass only moves the popup. Repacking visible sections here
        # made Type and everything below it jump after Games was already painted.

        # Width may change with mode — compute X after sizing.
        x_shift = menu.width() - self.btn_filter_pill.width()
        menu_x = button_bottom_left.x() - x_shift + 10
        host = None
        try:
            host = self.btn_filter_pill.window()
        except RuntimeError:
            host = None

        three_col = bool(getattr(menu, "_three_col", False))
        # 3-col may be wider than Choose-a-Clip — clamp to the main program shell.
        clamp = host
        if three_col:
            shell = getattr(self, "ui", None)
            try:
                if shell is not None and int(shell.width() or 0) > int(
                    (host.width() if host is not None else 0) or 0
                ):
                    clamp = shell
            except RuntimeError:
                pass

        if clamp is not None:
            try:
                pad = 12 if three_col else 8
                min_x = clamp.mapToGlobal(QPoint(pad, 0)).x()
                max_x = clamp.mapToGlobal(
                    QPoint(max(pad, clamp.width() - menu.width() - pad), 0)
                ).x()
                if three_col:
                    # Keep the right edge near the filter pill.
                    pill_right = self.btn_filter_pill.mapToGlobal(
                        QPoint(self.btn_filter_pill.width(), 0)
                    ).x()
                    menu_x = pill_right - menu.width() + 12
                menu_x = max(min_x, min(menu_x, max_x))
            except RuntimeError:
                pass

        menu.move(menu_x, menu_y)

    def _filter_menu_data_key(self):
        """Read cheap row metadata; never parse dates or rebuild widgets here."""
        from steempeg.ui.ui_theme import get_ui_theme

        table = self.ui.table_clips
        rows = []
        for row in range(table.rowCount()):
            cells = [table.item(row, col) for col in range(4)]
            game = cells[0]
            rows.append((
                tuple(cell.text() if cell is not None else "" for cell in cells),
                (game.data(Qt.UserRole), game.data(Qt.UserRole + 2),
                 game.data(Qt.UserRole + 4), game.icon().cacheKey()) if game is not None else None,
            ))
        return (rows, tuple(getattr(self, "clips_folders", None) or []),
                repr(getattr(self, "saved_filter_state", None)),
                get_ui_theme(), tok.FONT_FAMILY_CSS, self._filter_menu_density())

    def _schedule_filter_menu_prepare(self, *_args):
        """Warm the hidden Qt popup after scanning or closing, on the GUI loop."""
        if getattr(self, "_is_closing", False) or getattr(self, "_clips_scan_active", False):
            return
        table = getattr(self.ui, "table_clips", None)
        try:
            model = table.model() if table is not None else None
        except RuntimeError:
            return  # Model teardown may emit rowsRemoved after its table is gone.
        if model is not None and getattr(self, "_filter_prepare_model", None) is not model:
            previous = getattr(self, "_filter_prepare_model", None)
            for name in ("dataChanged", "rowsInserted", "rowsRemoved", "modelReset", "layoutChanged"):
                if previous is not None:
                    try:
                        getattr(previous, name).disconnect(self._schedule_filter_menu_prepare)
                    except (RuntimeError, TypeError):
                        pass
                getattr(model, name).connect(self._schedule_filter_menu_prepare)
            self._filter_prepare_model = model
        timer = getattr(self, "_filter_prepare_timer", None)
        if timer is None:
            timer = QTimer(self.ui)
            timer.setSingleShot(True)
            timer.timeout.connect(self._warm_filter_menu)
            self._filter_prepare_timer = timer
        timer.start(250)

    def _warm_filter_menu(self):
        if getattr(self, "_is_closing", False) or getattr(self, "_clips_scan_active", False):
            return
        if not self.ui.isVisible():
            return
        menu = getattr(self, "filter_menu", None)
        if menu is not None and menu.isVisible():
            return
        if hasattr(self.ui, "table_clips"):
            self._prepare_filter_menu()

    def _prepare_filter_menu(self):
        """Keep a prepared popup until library data, theme or saved filters change."""
        key = self._filter_menu_data_key()
        menu = getattr(self, "filter_menu", None)
        if (menu is not None and getattr(menu, "_prepared_data_key", None) == key
                and menu.draft_signature() == getattr(menu, "_prepared_draft", None)):
            return menu
        if menu is not None:
            menu.deleteLater()
        menu = FilterMenu(self.ui)
        self.filter_menu = menu
        menu.gather_statistics(self)
        dense = self._filter_menu_density()
        if dense is not None:
            menu.apply_density(dense)
        menu._prepared_data_key = key
        menu._prepared_draft = menu.draft_signature()
        menu.closed.connect(self._schedule_filter_menu_prepare)
        return menu

    def show_filter_menu(self):
        """Toggle a prepared popup without rebuilding the library on each click."""
        if not hasattr(self, 'btn_filter_pill'): return
        if getattr(self, "_clips_scan_active", False):
            return
        menu = getattr(self, "filter_menu", None)
        if menu is not None and menu.isVisible():
            menu.hide()
            return
        if (menu is None or getattr(menu, "_prepared_data_key", None) != self._filter_menu_data_key()):
            self.sync_library_filter_view()
        menu = self._prepare_filter_menu()

        # Size + place while hidden, then show once — avoids stack↔3-col flash.
        self._position_filter_menu(relayout=True)
        self.btn_filter_pill.track_filter_popup(menu)
        menu.show()
        menu.raise_()
        menu.activateWindow()
        menu.setFocus(Qt.FocusReason.PopupFocusReason)

        # Geometry settle: move/ceiling only, then ensure first-show Win32 focus/hover.
        def _settle_popup():
            try:
                self._position_filter_menu(relayout=False)
                if menu.isVisible():
                    menu.raise_()
                    menu.activateWindow()
                    menu.setFocus(Qt.FocusReason.PopupFocusReason)
            except RuntimeError:
                pass

        QTimer.singleShot(0, _settle_popup)

    def apply_sorting(self):
        """ FAST INDEPENDENT SORTING ENGINE """
        if not hasattr(self.ui, 'table_clips'): return
        table = self.ui.table_clips
        sort_idx = self.combo_sort.currentIndex()
        selected_keys = self._table_selected_clip_keys()
        current_cell = table.item(table.currentRow(), 0)
        current_key = self._clip_key(current_cell.data(Qt.UserRole)) if current_cell else ""
        current_column = table.currentColumn()

        # Freezing graphics and signals for instant speed
        table.setUpdatesEnabled(False)
        was_blocked = table.blockSignals(True)
        # Qt's built-in table sort MUST stay off. With setSortingEnabled(True),
        # every setItem re-sorts by the header (game name) and setRowHidden
        # sticks to row indexes — Clear then looks like «old filter block,
        # then everyone else» because Default order never actually lands.
        table.setSortingEnabled(False)
        
        all_data = []
        for row in range(table.rowCount()):
            is_hidden = table.isRowHidden(row)
            row_items = [table.takeItem(row, col) for col in range(table.columnCount())]
            all_data.append({ 'table_items': row_items, 'orig_row': row, 'hidden': is_hidden })
            
        
        def get_sort_key(data):
            r = data['table_items']
            
            if sort_idx == 0:
                # Steam folder stamp (stable across Refresh); FS mtime only as fallback.
                clip_path = r[0].data(Qt.UserRole) if r[0] else ""
                return (
                    clip_folder_default_sort_key(clip_path),
                    os.path.normcase(os.path.normpath(str(clip_path or ""))),
                )
                
            if sort_idx in (1, 2): # GAME NAME
                txt = r[0].text().lower() if r[0] else ""
                return re.sub(r'[^a-zа-я0-9]', '', txt)
                
            if sort_idx in (3, 4): # TYPE
                txt = r[1].text().lower() if r[1] else ""
                return re.sub(r'[^a-zа-я0-9]', '', txt)

            if sort_idx in (5, 6): # HEALTH
                level = self._row_display_health_level(r[0]) if r[0] else health.ClipHealth.HEALTHY.value
                rank = {
                    health.ClipHealth.HEALTHY.value: 3,
                    health.ClipHealth.CURED.value: 2,
                    health.ClipHealth.DEGRADED.value: 1,
                    health.ClipHealth.DEAD.value: 0,
                }
                return rank.get(level, 1)
                
            if sort_idx in (7, 8): # DATE
                txt = re.sub(r'\s+', ' ', r[2].text().strip()) if r[2] else ""
                qdt = parse_clip_datetime_text(txt)
                if qdt is not None:
                    return qdt.toSecsSinceEpoch()
                return 0
                    
            if sort_idx in (9, 10): # DURATION
                txt = r[3].text() if r[3] else ""
                h = int(re.search(r'(\d+)h', txt).group(1)) if 'h' in txt else 0
                m = int(re.search(r'(\d+)m', txt).group(1)) if 'm' in txt else 0
                s = int(re.search(r'(\d+)s', txt).group(1)) if 's' in txt else 0
                return h * 3600 + m * 60 + s

            if sort_idx in (11, 12):  # FOLDER (library root / parent dir)
                clip_path = r[0].data(Qt.UserRole) if r[0] else ""
                roots = getattr(self, "clips_folders", None) or []
                return clip_folder_sort_key(clip_path, roots)

            return data['orig_row']

       
        reverse = sort_idx in (0, 2, 4, 6, 8, 10, 12)
        if sort_idx == 0:
            # Newest stamp first, then stable path (avoid reverse=True flipping the path).
            def default_order(data):
                stamp, path_key = get_sort_key(data)
                return (-float(stamp), path_key)

            all_data.sort(key=default_order)
        else:
            all_data.sort(key=get_sort_key, reverse=reverse)
        
        selection = QItemSelection()
        current_row = -1
        model = table.model()
        last_column = table.columnCount() - 1
        for new_row, data in enumerate(all_data):
            for col, item in enumerate(data['table_items']):
                table.setItem(new_row, col, item)
            table.setRowHidden(new_row, data['hidden'])
            title = table.item(new_row, 0)
            key = self._clip_key(title.data(Qt.UserRole)) if title else ""
            if key in selected_keys:
                selection.select(model.index(new_row, 0), model.index(new_row, last_column))
            if key and key == current_key:
                current_row = new_row

        # The table keeps selection indexes when rows are repopulated in place.
        # Restore by clip path before syncing the grid, without opening a preview.
        selection_model = table.selectionModel()
        selection_model.select(selection, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        if current_row >= 0:
            selection_model.setCurrentIndex(
                model.index(current_row, current_column),
                QItemSelectionModel.SelectionFlag.NoUpdate,
            )

        # Keep session snapshot rows aligned with the visible table order.
        rows = getattr(self, "_library_clip_rows", None)
        if rows:
            by_path = {os.path.normpath(r.full_path): r for r in rows}
            ordered: list[ScannedClip] = []
            seen: set[str] = set()
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                path = item.data(Qt.UserRole) if item else None
                if not path:
                    continue
                key = os.path.normpath(str(path))
                stored = by_path.get(key)
                if stored is not None and key not in seen:
                    ordered.append(stored)
                    seen.add(key)
            for stored in rows:
                key = os.path.normpath(stored.full_path)
                if key not in seen:
                    ordered.append(stored)
                    seen.add(key)
            self._library_clip_rows = ordered
            
        table.blockSignals(was_blocked)
        table.setUpdatesEnabled(True)
        # Keep auto-sort off after reorder (re-enable would wipe Default immediately).
        table.setSortingEnabled(False)
        
        
        if hasattr(self, 'fast_sync_grid'):
            self.fast_sync_grid()
        if hasattr(self, "_sync_progressive_grid_filter_visibility"):
            self._sync_progressive_grid_filter_visibility()
        self.sync_grid_from_table_selection()

    

    # --- TRUE HIGH-END FULLSCREEN SYSTEM ---
    def get_game_name(self, app_id, *, allow_fetch: bool = True):
        app_id = str(app_id)
        # 1. Cache first
        if app_id in self.game_names_cache:
            return self.game_names_cache[app_id]
        # 1b. Local Steam appmanifest (installed libraries)
        local = games.find_local_steam_game_name(app_id)
        if local:
            self.game_names_cache[app_id] = local
            self.save_json_cache()
            return local
        if not allow_fetch:
            return f"Unknown Game ({app_id})"
        # 2. Otherwise, ask Steam once and remember
        name = games.fetch_game_name(app_id)
        if name:
            self.game_names_cache[app_id] = name
            self.save_json_cache()
            return name
        return f"Unknown Game ({app_id})"
    



    

    
    def _icon_from_disk(self, icon_path: str, app_id: str | None = None) -> QIcon:
        pixmap = QPixmap(icon_path)
        if pixmap.isNull():
            return QIcon()
        from steempeg.ui.icon_shape import shaped_game_icon

        icon = shaped_game_icon(pixmap)
        if app_id:
            self.game_icons_cache[str(app_id)] = icon
        return icon

    def refresh_game_icon_shapes(self, shape: str | None = None) -> None:
        """Re-shape cached game icons after Settings → Visual change (in-place, no grid rebuild)."""
        import logging

        from steempeg.core.rendered_media import parse_app_id_from_clip_folder
        from steempeg.ui.icon_shape import get_icon_shape, set_icon_shape

        if shape is not None:
            set_icon_shape(shape)
        applied = get_icon_shape()
        logging.info("Game icon shape → %s", applied)

        cache = getattr(self, "game_icons_cache", None)
        if isinstance(cache, dict):
            cache.clear()

        if hasattr(self.ui, "table_clips"):
            table = self.ui.table_clips
            seen: set[str] = set()
            for row in range(table.rowCount()):
                item = table.item(row, 0)
                if not item:
                    continue
                clip_path = item.data(Qt.UserRole)
                app_id = None
                if clip_path:
                    app_id = parse_app_id_from_clip_folder(os.path.basename(str(clip_path)))
                if not app_id:
                    app_id = self._app_id_for_clip_path(clip_path)
                if not app_id or app_id in seen:
                    continue
                seen.add(app_id)
                icon = self.get_game_icon(app_id, allow_download=False)
                if not icon.isNull():
                    # Table rows only — grid is handled in a single pass below.
                    for r in range(table.rowCount()):
                        cell = table.item(r, 0)
                        if not cell:
                            continue
                        if self._app_id_for_clip_path(cell.data(Qt.UserRole)) != app_id:
                            continue
                        cell.setIcon(icon)
            try:
                table.viewport().update()
            except Exception as exc:
                logging.debug("clips table viewport update failed: %s", exc)

        try:
            self._refresh_grid_game_icon_shapes()
        except Exception:
            logging.exception("grid icon shape refresh failed")

        try:
            self._refresh_queue_game_icon_shapes()
        except Exception:
            logging.exception("queue icon shape refresh failed")

        try:
            self._refresh_header_game_icon_shapes()
        except Exception:
            logging.exception("header icon shape refresh failed")

        if hasattr(self, "table_rendered") and self.table_rendered is not None:
            try:
                from steempeg.ui.icon_shape import shaped_game_icon

                _icon_role = Qt.ItemDataRole.UserRole + 8
                for row in range(self.table_rendered.rowCount()):
                    item = self.table_rendered.item(row, 0)
                    if not item:
                        continue
                    path = item.data(_icon_role) or ""
                    if path and os.path.isfile(str(path)):
                        pix = QPixmap(str(path))
                        if not pix.isNull():
                            item.setIcon(shaped_game_icon(pix))
                self.table_rendered.viewport().update()
            except Exception as exc:
                logging.warning("rendered icon refresh failed: %s", exc)

    def _refresh_grid_game_icon_shapes(self) -> None:
        """Update existing ClipCard icon_label pixmaps without rebuilding the grid."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import (
            ICON_SHAPE_CIRCLE,
            get_icon_shape,
            shaped_game_icon_pixmap,
        )

        unknown = get_resource_path("unknown_icon.png")

        def _reshape_card(card, pix_path: str, *, force_circle: bool = False) -> None:
            if card is None or not hasattr(card, "icon_label"):
                return
            if not pix_path or not os.path.isfile(pix_path):
                pix_path = unknown
                force_circle = True
            if not pix_path or not os.path.isfile(pix_path):
                return
            src = QPixmap(pix_path)
            if src.isNull():
                return
            shape = (
                ICON_SHAPE_CIRCLE
                if force_circle or os.path.basename(pix_path).lower() == "unknown_icon.png"
                else get_icon_shape()
            )
            from steempeg.ui.icon_utils import apply_square_icon

            apply_square_icon(
                card.icon_label,
                shaped_game_icon_pixmap(src, 24, shape),
                24,
            )

        if hasattr(self, "grid_clips"):
            for idx in range(self.grid_clips.count()):
                item = self.grid_clips.item(idx)
                if item is None:
                    continue
                clip_path = item.data(Qt.UserRole + 1)
                app_id = self._app_id_for_clip_path(clip_path)
                icon_path = (
                    games.game_icon_cache_path(self.cache_dir, app_id) if app_id else ""
                )
                _reshape_card(self.grid_clips.itemWidget(item), icon_path)

        if hasattr(self, "grid_rendered") and hasattr(self, "table_rendered"):
            _icon_role = Qt.ItemDataRole.UserRole + 8
            for idx in range(self.grid_rendered.count()):
                item = self.grid_rendered.item(idx)
                if item is None:
                    continue
                icon_path = ""
                row = item.data(Qt.UserRole)
                if isinstance(row, int):
                    cell = self.table_rendered.item(row, 0)
                    if cell is not None:
                        icon_path = cell.data(_icon_role) or ""
                _reshape_card(self.grid_rendered.itemWidget(item), str(icon_path or ""))

    def _refresh_queue_game_icon_shapes(self) -> None:
        """Re-shape game icons on existing queue cards (no panel rebuild)."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import shaped_game_icon_pixmap
        from steempeg.ui.queue_card_shared import set_game_icon_label

        panel = getattr(self, "render_queue_panel", None)
        if panel is None:
            return
        for card in getattr(panel, "_card_widgets", []) or []:
            job = getattr(card, "_job", None)
            if job is None:
                continue
            if hasattr(card, "_game_icon"):
                set_game_icon_label(card._game_icon, job, size=28)
            icon_label = getattr(card, "_icon_label", None)
            if icon_label is None:
                continue
            icon_path = getattr(job, "game_icon_path", "") or ""
            unknown = get_resource_path("unknown_icon.png")
            pix_path = icon_path if icon_path and os.path.exists(icon_path) else unknown
            if pix_path and os.path.exists(pix_path):
                from steempeg.ui.icon_utils import apply_square_icon

                src = QPixmap(pix_path)
                shaped = shaped_game_icon_pixmap(src, 24) if not src.isNull() else None
                apply_square_icon(icon_label, shaped, 24)

    def _refresh_header_game_icon_shapes(self) -> None:
        """Re-shape player header / bottom summary / center place logo icons."""
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import (
            ICON_SHAPE_CIRCLE,
            shaped_game_icon_pixmap,
        )

        path = self._resolve_header_game_icon_path()
        unknown = get_resource_path("unknown_icon.png")
        if not path or not os.path.isfile(path):
            path = unknown
        is_unknown = os.path.basename(path).lower() == "unknown_icon.png"
        shape = ICON_SHAPE_CIRCLE if is_unknown else None

        from steempeg.ui.icon_utils import apply_square_icon
        from steempeg.ui.player_header_layout import player_header_icon_px

        header_icon_px = player_header_icon_px(self)
        for attr, size in (
            ("custom_icon_label", header_icon_px),
            ("bottom_icon_label", 24),
        ):
            label = getattr(self, attr, None)
            if label is None:
                continue
            label.setStyleSheet("background: transparent; border: none;")
            src = QPixmap(path)
            shaped = shaped_game_icon_pixmap(src, size, shape) if not src.isNull() else None
            apply_square_icon(label, shaped, size)

        place = getattr(self, "place_logo", None)
        if place is not None and place.isVisible():
            logo_path = themed_asset_path("logo.png")
            place_path = path
            if is_unknown and logo_path and os.path.isfile(logo_path):
                place_path = logo_path
            place.setStyleSheet("background: transparent; border: none;")
            src = QPixmap(place_path)
            shaped = shaped_game_icon_pixmap(src, 80, shape) if not src.isNull() else None
            apply_square_icon(place, shaped, 80)

    def _icon_path_for_current_rendered(self) -> str:
        """Game icon path for the active Rendered-videos selection (if any)."""
        _icon_role = Qt.ItemDataRole.UserRole + 8
        _game_role = Qt.ItemDataRole.UserRole + 6
        table = getattr(self, "table_rendered", None)
        if table is not None:
            row = table.currentRow()
            if row >= 0:
                item = table.item(row, 0)
                if item is not None:
                    stored = item.data(_icon_role) or ""
                    if stored and os.path.isfile(str(stored)):
                        return str(stored)
                    if (item.data(_game_role) or "") == "Unknown":
                        from steempeg.infra.paths import get_resource_path

                        unknown = get_resource_path("unknown_icon.png")
                        return unknown if os.path.isfile(unknown) else ""

        file_path = getattr(self, "_rendered_media_path", None) or ""
        if file_path and hasattr(self, "_resolved_rendered_meta"):
            try:
                _title, icon_path, _thumb, is_unknown, _key = self._resolved_rendered_meta(
                    file_path, os.path.basename(str(file_path))
                )
            except Exception:
                icon_path = ""
                is_unknown = False
            if icon_path and os.path.isfile(str(icon_path)):
                return str(icon_path)
            if is_unknown:
                from steempeg.infra.paths import get_resource_path

                unknown = get_resource_path("unknown_icon.png")
                return unknown if os.path.isfile(unknown) else ""
        return ""

    def _resolve_header_game_icon_path(self) -> str:
        """Best path for the player header game icon (clips or rendered)."""
        panel = getattr(self, "_library_panel_mode", "clips")
        rendered_path = getattr(self, "_rendered_media_path", None)
        if panel == "rendered" or rendered_path:
            rendered_icon = self._icon_path_for_current_rendered()
            if rendered_icon:
                # Keep current_game_icon in sync so later refreshes stay correct.
                self.current_game_icon = rendered_icon
                return rendered_icon

        path = getattr(self, "current_game_icon", "") or ""
        if path and os.path.isfile(path):
            return path

        # Last resort: re-derive from sticky export clip / preview clip.
        clip_path = None
        if hasattr(self, "_current_header_clip_path"):
            try:
                clip_path = self._current_header_clip_path()
            except Exception:
                clip_path = None
        if not clip_path:
            clip_path = getattr(self, "_preview_clip_path", None)
        if clip_path:
            parts = os.path.basename(str(clip_path)).split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                cache_icon = games.game_icon_cache_path(self.cache_dir, parts[1])
                if os.path.isfile(cache_icon):
                    self.current_game_icon = cache_icon
                    return cache_icon
        return path or ""

    def _app_id_for_clip_path(self, clip_path: str | None) -> str | None:
        if not clip_path:
            return None
        parts = os.path.basename(clip_path).split("_")
        if len(parts) >= 4 and parts[1].isdigit():
            return parts[1]
        return None

    def _apply_game_icon_to_rows(self, app_id: str, icon: QIcon) -> None:
        if icon.isNull() or not hasattr(self.ui, "table_clips"):
            return

        app_id = str(app_id)
        table = self.ui.table_clips
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if not item:
                continue
            if self._app_id_for_clip_path(item.data(Qt.UserRole)) != app_id:
                continue
            item.setIcon(icon)

        if not hasattr(self, "grid_clips"):
            return
        for idx in range(self.grid_clips.count()):
            item = self.grid_clips.item(idx)
            if item is None:
                continue
            clip_path = item.data(Qt.UserRole + 1)
            if self._app_id_for_clip_path(clip_path) != app_id:
                continue
            card = self.grid_clips.itemWidget(item)
            if card is None or not hasattr(card, "icon_label"):
                continue
            icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
            if os.path.isfile(icon_path):
                pixmap = QPixmap(icon_path)
                if not pixmap.isNull():
                    from steempeg.ui.icon_shape import shaped_game_icon_pixmap
                    from steempeg.ui.icon_utils import apply_square_icon

                    apply_square_icon(
                        card.icon_label,
                        shaped_game_icon_pixmap(pixmap, 24),
                        24,
                    )

    def _backfill_missing_game_icons(self) -> None:
        """Retry icon fetch for games that still show a blank list icon after scan."""
        if not hasattr(self.ui, "table_clips"):
            return

        missing: set[str] = set()
        for row in range(self.ui.table_clips.rowCount()):
            item = self.ui.table_clips.item(row, 0)
            if not item or not item.icon().isNull():
                continue
            app_id = self._app_id_for_clip_path(item.data(Qt.UserRole))
            if app_id:
                missing.add(app_id)

        if not missing:
            return

        for app_id in sorted(missing):
            icon = self.get_game_icon(app_id, allow_download=True)
            if not icon.isNull():
                self._apply_game_icon_to_rows(app_id, icon)

    def get_game_icon(self, app_id, *, allow_download: bool = True):
        app_id = str(app_id)
        cached = self.game_icons_cache.get(app_id)
        if cached is not None and not cached.isNull():
            return cached
        icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
        if not os.path.isfile(icon_path) or os.path.getsize(icon_path) <= 100:
            if not allow_download or not games.download_icon(app_id, self.cache_dir):
                return QIcon()
            icon_path = games.game_icon_cache_path(self.cache_dir, app_id)
        icon = self._icon_from_disk(icon_path, app_id)
        if icon.isNull():
            self.game_icons_cache.pop(app_id, None)
        return icon

    def set_view_mode(self, mode, *, relayout: bool = True):
        # Always apply table/grid visibility — chrome mode can desync from the
        # real view after restore, and a silent "already grid" must still flip.
        if mode == "list":
            self.grid_clips.hide()
            self.ui.table_clips.show()
        else:
            self.ui.table_clips.hide()
            self.grid_clips.show()

            # HARD GEOMETRY RECALCULATION — only when the user flips List↔Grid
            # or geometry truly changed. Tab switches must not pay doItemsLayout.
            if relayout:
                self.grid_clips.doItemsLayout()

            if self.grid_clips.selectedItems():
                self.grid_clips.scrollToItem(self.grid_clips.selectedItems()[0])

        chrome = getattr(self, "card_size_chrome", None) or getattr(
            self, "view_mode_chrome", None
        )
        if chrome is not None and hasattr(chrome, "set_mode"):
            chrome.set_mode(mode, emit=False)
        elif mode == "list":
            self.btn_view_list.setStyleSheet(self.toggle_style_active)
            self.btn_view_grid.setStyleSheet(self.toggle_style_inactive)
        else:
            self.btn_view_list.setStyleSheet(self.toggle_style_inactive)
            self.btn_view_grid.setStyleSheet(self.toggle_style_active)

        QTimer.singleShot(0, self._sync_library_scrollbars)

    def apply_clips_card_size(self) -> None:
        """Re-grid Clips cards for the current ``_clips_card_size``."""
        from steempeg.ui.library.card_sizes import card_grid_size, card_size_spec

        grid = getattr(self, "grid_clips", None)
        if grid is None:
            return
        size = getattr(self, "_clips_card_size", "big")
        spec = card_size_spec(size)
        progressive = bool(getattr(self, "_clips_progressive_active", False))
        if progressive:
            self._queue_clips_traversed(grid)
        grid.setSpacing(spec.spacing)
        grid.setGridSize(card_grid_size(size))
        live = getattr(self, "_clip_live_paths", None)
        if isinstance(live, set):
            live.clear()
        previously_materialized = []
        for i in range(grid.count()):
            item = grid.item(i)
            if item is None:
                continue
            item.setSizeHint(_clips_card_cell_size(self))
            w = grid.itemWidget(item)
            if w is not None:
                if progressive and not item.isHidden():
                    previously_materialized.append(item)
                grid.removeItemWidget(item)
                w.deleteLater()
        # Layout first — visualRect is often 0×0 until this pass, and the old
        # order (refresh then layout) left empty placeholders after Small.
        try:
            grid.doItemsLayout()
        except Exception:
            pass
        # Size change must rematerialize even when progressive is off (full
        # Refresh) or scroll-idle gating would skip the viewport pass.
        self._clips_scroll_active = False
        if progressive:
            self._clips_last_painted_view = None
            self._clips_refresh_viewport()
            self._queue_clips_seen(previously_materialized)
            self._schedule_clips_idle_fill()
            # Second chance after Qt settles the new grid geometry.
            QTimer.singleShot(0, self._clips_refresh_viewport)
            QTimer.singleShot(50, self._clips_refresh_viewport)
        else:
            for i in range(grid.count()):
                item = grid.item(i)
                if item is not None and not item.isHidden():
                    self._attach_clip_card_to_grid_item(item)
        # Force selection chrome onto the new widgets (bookkeeping may still
        # match the table and early-return otherwise).
        self._clips_visual_selected_rows = None
        if hasattr(self, "_sync_grid_card_visuals"):
            self._sync_grid_card_visuals()
        QTimer.singleShot(0, self._sync_library_scrollbars)
