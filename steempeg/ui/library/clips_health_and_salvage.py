"""Clip/rendered health caches, health menus, remux helpers, and salvage/cure logic."""
from __future__ import annotations

import logging
import os
import shutil
import time
from PySide6.QtCore import Qt, QPoint, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QWidget, QWidgetAction
from steempeg.ui.icon_assets import health_icon
from steempeg.ui import design_tokens as tok
from steempeg.ui.library.refresh_workers import RenderedRemuxWorker
from steempeg.library.scan import _find_mpd, _parse_duration_from_mpd
from steempeg.core.dash import health
from steempeg.infra import cache as json_cache
from steempeg.ui.message_dialog import steempeg_information, steempeg_question, steempeg_warning
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.clips_constants import (
    _CLIP_CURED_ROLE,
    _CLIP_DURATION_PLACEHOLDERS,
    _CLIP_HEALTH_ISSUES_ROLE,
    _CLIP_HEALTH_ROLE,
    _format_library_duration_sec,
)


_SALVAGE_VERIFY_DELAY_MS = 5000


class LibraryHealthSalvageMixin:
    """Mixin slice extracted from ``steempeg.ui.library.controller.LibraryMixin``."""

    def _clip_health_cache_path(self):
        return os.path.join(self.cache_dir, "clip_health_cache.json")

    def _ensure_clip_health_cache(self):
        if not hasattr(self, "_clip_health_cache"):
            self._clip_health_cache = json_cache.read_json(self._clip_health_cache_path(), default={})

    def _save_clip_health_cache(self):
        self._ensure_clip_health_cache()
        json_cache.write_json(self._clip_health_cache_path(), self._clip_health_cache)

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

        if self._is_clip_salvage_verifying(clip_path):
            from steempeg.ui.player.clip_health_chrome import apply_clip_health_verifying_button

            apply_clip_health_verifying_button(
                self.btn_clip_health,
                pad=getattr(self, "_player_header_status_pad", None) or "4px 12px 4px 10px",
                font_px=int(getattr(self, "_player_header_status_font", 13) or 13),
                icon_px=int(getattr(self, "_player_header_status_icon", 18) or 18),
                min_h=int(getattr(self, "_player_header_status_min_h", 30) or 30),
            )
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
        """Remux with -shortest off the UI thread, then re-assess and mark cured."""
        from steempeg.core.rendered_media import resolve_ffmpeg_exe

        if not file_path or not os.path.isfile(file_path):
            return
        if self._refresh_menu_busy():
            if hasattr(self, "set_status"):
                self.set_status("A library refresh job is already running…")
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
        if hasattr(self, "set_status"):
            self.set_status("Re-muxing rendered clip with -shortest…")
        worker = RenderedRemuxWorker(
            file_path,
            ffmpeg_exe,
            getattr(self, "cache_dir", None),
            self.ui,
        )
        self._rendered_remux_worker = worker
        worker.finished_remux.connect(self._on_rendered_remux_finished)
        worker.failed.connect(self._on_refresh_worker_failed)
        worker.start()

    def _on_rendered_remux_finished(self, payload: dict) -> None:
        from steempeg.core.rendered_media import is_sane_media_duration

        self._rendered_remux_worker = None
        file_path = payload.get("file_path") or ""
        assessment = payload.get("assessment")
        if not payload.get("ok") or assessment is None:
            if hasattr(self, "set_status"):
                self.set_status("Remux failed.")
            steempeg_warning(
                self.ui,
                "Remux shortest",
                "Remux failed. The original file was left unchanged when possible.",
            )
            return

        self._store_rendered_health_cache(file_path, assessment)
        self._save_rendered_health_cache()
        self._rendered_health_cache_dirty = 0
        playable = assessment.duration_stream_sec or assessment.duration_sec
        if is_sane_media_duration(playable):
            self._refresh_rendered_playback_duration(file_path, float(playable))
        playing = getattr(self, "_rendered_media_path", None)
        if playing and os.path.normpath(playing) == os.path.normpath(file_path):
            if hasattr(self, "play_media_file"):
                self.play_media_file(file_path)
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        if hasattr(self, "set_status"):
            self.set_status("Remux complete.")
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
        if not skip_verify and not self._is_clip_cured(clip_path):
            self._schedule_salvage_verification(clip_path)
            if hasattr(self, "update_clip_health_button"):
                self.update_clip_health_button()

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
        cache_key = norm
        entry = self._salvage_verified_cache.get(norm)
        if entry is None:
            target_fold = os.path.normcase(norm)
            for k, v in self._salvage_verified_cache.items():
                if os.path.normcase(os.path.normpath(str(k))) == target_fold:
                    cache_key = k
                    entry = v
                    break
        if not entry or not entry.get("cured"):
            return None
        if not os.path.isdir(norm):
            return None
        mtime = self._clip_folder_mtime(norm)
        if not mtime:
            return None
        # Cured is user-verified — marker/thumbnail/cache writes must not revoke it.
        if entry.get("mtime") != mtime or cache_key != norm:
            entry = dict(entry)
            entry["mtime"] = mtime
            if cache_key != norm and cache_key in self._salvage_verified_cache:
                del self._salvage_verified_cache[cache_key]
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
        return bool(entry and (entry.get("cured") or entry.get("auto_play")))

    def _is_clip_salvage_verifying(self, clip_path: str | None) -> bool:
        """True while ``clip_path`` is awaiting or running salvage verification."""
        if not clip_path or self._is_clip_cured(clip_path):
            return False
        norm = os.path.normcase(os.path.normpath(str(clip_path)))
        for attr in ("_salvage_verify_pending", "_salvage_verify_active_path"):
            val = getattr(self, attr, None)
            if val and os.path.normcase(os.path.normpath(str(val))) == norm:
                return True
        return False

    def _cancel_salvage_verification_timer(self, *, clear_pending: bool = False) -> None:
        timer = getattr(self, "_salvage_verify_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except RuntimeError:
                pass
        if clear_pending:
            self._salvage_verify_pending = None
            self._salvage_verify_active_path = None
            self._salvage_verify_shown = False

    def _schedule_salvage_verification(self, clip_path: str | None = None) -> None:
        pending = clip_path or getattr(self, "_salvage_verify_pending", None)
        if not pending or getattr(self, "_salvage_verify_shown", False):
            return
        norm = os.path.normpath(pending)
        if os.path.normpath(str(getattr(self, "_salvage_verify_pending", "") or "")) != norm:
            self._salvage_verify_pending = norm
        timer = getattr(self, "_salvage_verify_timer", None)
        if timer is not None and timer.isActive():
            return
        if timer is None:
            parent_obj = getattr(self, "ui", None)
            timer = QTimer(parent_obj if parent_obj is not None else None)
            timer.setSingleShot(True)
            timer.timeout.connect(self._maybe_offer_salvage_verification)
            self._salvage_verify_timer = timer
        timer.setInterval(_SALVAGE_VERIFY_DELAY_MS)
        timer.start(_SALVAGE_VERIFY_DELAY_MS)

    def _reset_salvage_playback_evidence(self, clip_path: str) -> None:
        norm = os.path.normpath(clip_path)
        if not hasattr(self, "_salvage_playback_evidence"):
            self._salvage_playback_evidence = {}
        self._salvage_playback_evidence[norm] = {
            "started_at": time.monotonic(),
            "max_time_pos": 0.0,
            "had_frame": False,
            "width": 0,
            "height": 0,
            "duration": 0.0,
            "eof_reached": False,
            "loaded_path": "",
            "samples": 0,
        }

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
            loaded = str(getattr(player, "path", "") or "")
            if loaded:
                evidence["loaded_path"] = os.path.normpath(loaded)
            if bool(getattr(player, "eof_reached", False)):
                evidence["eof_reached"] = True
            duration = float(getattr(player, "duration", 0) or 0)
            if duration > float(evidence.get("duration", 0.0) or 0.0):
                evidence["duration"] = duration
            evidence["samples"] = int(evidence.get("samples", 0)) + 1
            if bool(getattr(player, "idle_active", True)):
                return
            width = int(getattr(player, "width", 0) or 0)
            height = int(getattr(player, "height", 0) or 0)
            time_pos = float(getattr(player, "time_pos", 0) or 0)
            if width > 0:
                evidence["had_frame"] = True
                evidence["width"] = max(int(evidence.get("width", 0) or 0), width)
            if height > 0:
                evidence["height"] = max(int(evidence.get("height", 0) or 0), height)
            if time_pos > float(evidence.get("max_time_pos", 0.0) or 0.0):
                evidence["max_time_pos"] = time_pos
        except Exception:
            return

    def _investigate_salvage_playback(self, clip_path: str) -> tuple[bool, str, str]:
        """Verify salvage playback and return ``(ok, reason, report_log)``."""
        self._record_salvage_playback_evidence(clip_path)
        norm = os.path.normpath(clip_path)
        evidence = getattr(self, "_salvage_playback_evidence", {}).get(norm, {})
        note = getattr(self, "_salvage_build_notes", {}).get(norm, {})
        initial_issues = list(note.get("initial_issues") or [])
        if not initial_issues:
            try:
                initial_issues = list(self.get_clip_health_report(clip_path).issues or [])
            except Exception:
                initial_issues = []

        started_at = float(evidence.get("started_at", 0.0) or 0.0)
        elapsed_s = max(0.0, time.monotonic() - started_at) if started_at > 0 else 0.0
        samples = int(evidence.get("samples", 0) or 0)
        manifest_label = os.path.basename(str(note.get("manifest_path") or "session_salvage.mpd"))
        init_source = str(note.get("init_source") or "unknown")
        chunk_count = note.get("chunk_count")
        chunk_text = str(chunk_count) if chunk_count is not None else "unknown"

        lines = [
            f"Clip: {os.path.basename(norm) or norm}",
            f"Initial issues: {'; '.join(initial_issues) if initial_issues else 'none recorded'}",
            f"Manifest: {manifest_label}",
            f"Init source: {init_source}",
            f"Video chunks: {chunk_text}",
            f"Observation window: {elapsed_s:.2f}s (samples: {samples})",
        ]

        player = getattr(self, "player", None)
        if not player:
            reason = "Player is not available."
            lines.append("Active media match: False")
            lines.append(f"VERDICT: FAIL — {reason}")
            return False, reason, "\n".join(lines)

        try:
            idle_active = bool(getattr(player, "idle_active", True))
            eof_reached = bool(getattr(player, "eof_reached", False)) or bool(
                evidence.get("eof_reached")
            )
            live_loaded = str(getattr(player, "path", "") or "")
            recorded_loaded = str(evidence.get("loaded_path") or "")
            effective_loaded = os.path.normpath(live_loaded or recorded_loaded) if (
                live_loaded or recorded_loaded
            ) else ""
            salvage_mpds = [
                os.path.normpath(p) for p in self._salvage_manifests_on_disk(clip_path)
            ]
            media_match = True
            if salvage_mpds:
                if effective_loaded:
                    media_match = effective_loaded in salvage_mpds
                else:
                    media_match = False

            live_w = int(getattr(player, "width", 0) or 0)
            live_h = int(getattr(player, "height", 0) or 0)
            ev_w = int(evidence.get("width", 0) or 0)
            ev_h = int(evidence.get("height", 0) or 0)
            width = live_w or ev_w
            height = live_h or ev_h
            had_frame = bool(evidence.get("had_frame")) or live_w > 0
            live_time = float(getattr(player, "time_pos", 0) or 0)
            max_time = float(evidence.get("max_time_pos", 0.0) or 0.0)
            duration = max(
                float(getattr(player, "duration", 0) or 0),
                float(evidence.get("duration", 0.0) or 0.0),
            )
            res_text = f"{width}x{height}" if width > 0 and height > 0 else "none"

            lines.extend(
                [
                    f"Active media match: {media_match}",
                    f"idle_active: {idle_active} | eof_reached: {eof_reached}",
                    f"Decoded resolution: {res_text} | had_frame: {had_frame}",
                    f"max_time_pos: {max_time:.2f}s | live time_pos: {live_time:.2f}s"
                    f" | duration: {duration:.2f}s",
                ]
            )

            if not media_match:
                reason = "The salvage manifest is not the active media."
                lines.append(f"VERDICT: FAIL — {reason}")
                return False, reason, "\n".join(lines)

            has_evidence = had_frame or max(live_time, max_time) >= 0.35
            if idle_active and not has_evidence:
                reason = "Playback is idle."
                lines.append(f"VERDICT: FAIL — {reason}")
                return False, reason, "\n".join(lines)

            if has_evidence:
                lines.append(
                    "VERDICT: PASS — Real decoded playback confirmed; clip marked Cured."
                )
                return True, "", "\n".join(lines)

            reason = "No decoded playback was detected."
            lines.append(f"VERDICT: FAIL — {reason}")
            return False, reason, "\n".join(lines)
        except Exception as exc:
            reason = str(exc)
            lines.append(f"VERDICT: FAIL — {reason}")
            return False, reason, "\n".join(lines)

    def _validate_salvage_playback(self, clip_path: str) -> tuple[bool, str]:
        """Internal check that salvage playback is actually decoding."""
        ok, reason, _report_log = self._investigate_salvage_playback(clip_path)
        return ok, reason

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
        self._fill_missing_clip_row_duration(clip_path, persist=False)
        # Keep Filters → Cured chip in sync (hidden until the first cured row).
        menu = getattr(self, "filter_menu", None)
        if menu is not None and hasattr(menu, "_sync_cured_health_pill"):
            try:
                menu._sync_cured_health_pill()
            except Exception:
                pass
        # Update only the matching ClipCard in-place — rebuilding the whole grid
        # (build_netflix_grid) stalls the UI thread for hundreds of cards.
        grid = getattr(self, "grid_clips", None)
        if grid is not None:
            norm_key = os.path.normcase(norm)
            cured_color = health.HEALTH_COLORS[health.ClipHealth.CURED]
            for i in range(grid.count()):
                gitem = grid.item(i)
                if gitem is None:
                    continue
                item_path = gitem.data(Qt.UserRole + 1)
                if not item_path or os.path.normcase(os.path.normpath(str(item_path))) != norm_key:
                    continue
                card = grid.itemWidget(gitem)
                if card is not None:
                    if hasattr(card, "set_health_color"):
                        card.set_health_color(cured_color)
                    if hasattr(card, "set_unavailable"):
                        card.set_unavailable(dead=False, no_preview=not card.has_thumbnail())
                break
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()
        if hasattr(self, "_sync_start_render_enabled"):
            self._sync_start_render_enabled()
        if hasattr(self, "_persist_clips_library_snapshot"):
            QTimer.singleShot(500, self._persist_clips_library_snapshot)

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
            self._cancel_salvage_verification_timer(clear_pending=True)
            return

        from steempeg.ui.dead_clip_dialogs import (
            DeadClipSalvageVerifyDialog,
            dialog_theme,
            show_salvage_verdict_dialog,
        )

        self._salvage_verify_active_path = os.path.normpath(clip_path)
        if hasattr(self, "update_clip_health_button"):
            self.update_clip_health_button()

        dlg = DeadClipSalvageVerifyDialog(parent=self.ui, **dialog_theme(self))
        try:
            try:
                accepted = bool(dlg.exec() and dlg.accepted_yes)
            finally:
                dlg.deleteLater()
            if accepted:
                ok, reason, report_log = self._investigate_salvage_playback(clip_path)
                if ok:
                    self._mark_clip_cured(clip_path, auto_play=True)
                    show_salvage_verdict_dialog(
                        self.ui,
                        verified=True,
                        report_log=report_log,
                    )
                else:
                    show_salvage_verdict_dialog(
                        self.ui,
                        verified=False,
                        summary=f"Internal verification could not confirm playback: {reason}",
                        report_log=report_log,
                    )
        finally:
            self._salvage_verify_active_path = None
            self._cancel_salvage_verification_timer(clear_pending=True)
            if hasattr(self, "update_clip_health_button"):
                self.update_clip_health_button()

    def _maybe_offer_salvage_verification(self) -> None:
        pending = getattr(self, "_salvage_verify_pending", None)
        if not pending or getattr(self, "_salvage_verify_shown", False):
            return
        preview = getattr(self, "_preview_clip_path", None)
        if preview and os.path.normpath(str(preview)) != os.path.normpath(pending):
            self._cancel_salvage_verification_timer(clear_pending=True)
            return
        self._record_salvage_playback_evidence(clip_path=pending)
        self._salvage_verify_shown = True
        clip_path = pending
        self._salvage_verify_pending = None
        self._cancel_salvage_verification_timer(clear_pending=False)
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
        donor_source_label = ""
        try:
            initial_issues = list(self.get_clip_health_report(clip_path).issues or [])
        except Exception:
            initial_issues = []

        for root, _dirs, files in os.walk(clip_path):
            video_chunks = [
                f for f in files if f.startswith("chunk-stream0-") and f.endswith(".m4s")
            ]
            if not video_chunks:
                continue

            own_init = os.path.join(root, "init-stream0.m4s")
            own_ok = os.path.isfile(own_init) and os.path.getsize(own_init) >= 100
            init_source = "own init-stream0.m4s"

            try:
                if own_ok:
                    path = repair.recover_orphaned_clip(
                        root, out_name="session_salvage.mpd", probe_resolution=True,
                    )
                else:
                    if donor_init is None:
                        donor_init = self._find_donor_init(app_id, exclude=clip_path)
                        if donor_init:
                            if os.path.sep + "donors" + os.path.sep in os.path.normpath(donor_init):
                                donor_source_label = f"bundled donor pack (app {app_id})"
                            else:
                                donor_folder = os.path.basename(os.path.dirname(donor_init))
                                donor_source_label = f"borrowed library donor ({donor_folder})"
                    if not donor_init:
                        continue
                    borrowed = os.path.join(root, "init-stream0-salvage.m4s")
                    shutil.copy2(donor_init, borrowed)
                    init_source = donor_source_label or "borrowed donor init"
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
                if not hasattr(self, "_salvage_build_notes"):
                    self._salvage_build_notes = {}
                self._salvage_build_notes[os.path.normpath(clip_path)] = {
                    "manifest_path": path,
                    "init_source": init_source,
                    "chunk_count": len(video_chunks),
                    "initial_issues": initial_issues,
                }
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
