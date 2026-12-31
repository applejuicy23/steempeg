"""Quality/bitrate preset population, Target File Size slider math, and live summary."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
import re
from datetime import timedelta
from PySide6.QtCore import QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QSizePolicy
from steempeg.core.games import game_icon_cache_path
from steempeg.infra.paths import format_display_path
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
from steempeg.core.dash import mpd
from steempeg.infra.paths import get_resource_path
from steempeg.render import bitrate
from steempeg.render.output_formats import (
    KNOWN_OUTPUT_EXTENSIONS,
    audio_needs_bitrate,
    is_valid_output_combo,
    output_extension,
)
from steempeg.ui.pro_appearance import themed_asset_path
from steempeg.render.queue import resolve_job_game_icon_path
from steempeg.core.trim_model import snapshot_from_settings
from steempeg.render.queue_display import (
    encoder_vendor_logo_key,
    format_dash_job_summary,
    format_direct_quality_fps,
)
from steempeg.ui.widgets.combo_chrome import (
    find_enabled_combo_text,
    set_combo_index_if_enabled,
    set_combo_item_enabled,
)
from steempeg.ui.render_job_builder import DIRECT_COPY_ENCODER_LABEL, _real_encoder_from_combo


def _format_mbit(kbps: float | int) -> str:
    """Show bitrate as Mbit/s with one decimal (e.g. 22.3, 55, 0.3 Mbit)."""
    mbps = float(kbps) / 1000.0
    rounded = round(mbps, 1)
    if abs(rounded - round(rounded)) < 1e-9:
        return f"{int(round(rounded))} Mbit"
    return f"{rounded:.1f} Mbit"


def _source_vbitrate_label(mbps: float) -> str:
    """Source Info video-bitrate line; Unknown when the probe has no value."""
    if mbps > 0:
        return f"Video Bitrate: {bitrate.format_video_mbps(mbps)}"
    return "Video Bitrate: Unknown"


def _fmt_mbps(value: float) -> str:
    """Format a Mbps value for the bitrate dropdown.

    Whole/large numbers stay short ("12", "7.5"), but sub-1-Mbps values keep enough
    precision to stay distinct instead of all rounding to "0.1" / "0.0" — which is
    exactly what happened at 144p with a low FPS multiplier (e.g. 0.13 / 0.08 / 0.05
    / 0.03 was collapsing to 0.1 / 0.1 / 0.1 / 0.0).
    """
    if value >= 1:
        return f"{value:.1f}".rstrip("0").rstrip(".") if value % 1 else str(int(value))
    # Below 1 Mbps: two decimals, but never show a meaningless 0.00.
    return f"{max(value, 0.01):.2f}".rstrip("0").rstrip(".")


class RenderQualityTargetMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def _populate_quality_options_for_clip(
        self, clip_path: str, *, preserve_ui_selection: bool = False, settings_only: bool = False,
    ) -> None:
        """Fill render settings combos from clip metadata (no preview/header)."""
        self._current_source_has_video = True
        self._current_source_video_codec = ""
        self._current_source_audio_codec = ""
        clip_path = os.path.normpath(clip_path)
        current_quality = ""
        current_fps = ""
        current_bitrate = ""
        if preserve_ui_selection:
            current_quality = self.ui.combo_quality.currentText() if hasattr(self.ui, "combo_quality") else ""
            current_fps = self.ui.combo_fps.currentText() if hasattr(self.ui, "combo_fps") else ""
            current_bitrate = self.ui.combo_bitrate.currentText() if hasattr(self.ui, "combo_bitrate") else ""

        clip_folder_name = os.path.basename(clip_path)
        parts = clip_folder_name.split("_")
        if not settings_only:
            if len(parts) >= 2 and parts[1].isdigit():
                self.current_game_icon = game_icon_cache_path(self.cache_dir, parts[1])
            else:
                self.current_game_icon = ""

        if hasattr(self.ui, "input_filename"):
            self.ui.input_filename.setText(f"{clip_folder_name}_rendered")

        all_mpds = self.get_all_mpd_paths(clip_path)
        if not settings_only and hasattr(self, "update_clip_open_loading_progress"):
            self.update_clip_open_loading_progress(18)
        if not all_mpds:
            self.ui.source_label.setText("Source: No MPD files found")
            self.ui.orig_res_label.setText("Original resolution: Unknown")
            if hasattr(self.ui, "label_vbitrate"):
                self.ui.label_vbitrate.setText("Video Bitrate: Unknown")
            if hasattr(self.ui, "label_abitrate"):
                self.ui.label_abitrate.setText("Audio Bitrate: Unknown")
            self.ui.combo_quality.clear()
            return

        # Detect whether the source actually carries an audio track. Salvaged clips
        # (and some Steam recordings) have video only; without this the audio format/
        # bitrate combos would offer choices for a track that doesn't exist.
        self._current_clip_has_audio = self._detect_clip_has_audio(all_mpds)
        if not settings_only and hasattr(self, "update_clip_open_loading_progress"):
            self.update_clip_open_loading_progress(28)

        source_dirs = [os.path.dirname(m) for m in all_mpds]
        unique_source_dirs = list(dict.fromkeys(source_dirs))
        self.current_source_raw_paths = "\n".join(unique_source_dirs)

        if hasattr(self.ui.source_label, "set_sources"):
            self.ui.source_label.set_sources(unique_source_dirs)
        else:
            self.ui.source_label.setText("Source:\n" + "\n".join(unique_source_dirs))

        unique_resolutions = set()
        max_height = 0
        self.current_orig_bitrate = 0
        self.current_orig_audio_bitrate = 192
        for mpd_path in all_mpds:
            try:
                with open(mpd_path, "r", encoding="utf-8") as file:
                    content = file.read()
                    clip_full_path = os.path.dirname(mpd_path)
                    # Duration from XML only — folder_size walk deferred (thousands of chunks).
                    size_str, duration_str = self.get_clip_size_and_duration(
                        clip_full_path, content, measure_size=False,
                        update_playback_duration=not settings_only,
                    )
                    if hasattr(self.ui, "label_size"):
                        self.ui.label_size.setText(f"Size: {size_str}")
                    if hasattr(self.ui, "label_duration"):
                        self.ui.label_duration.setText(f"Time: {duration_str}")
                    # Keep SteempegUI header meta in sync once duration is known.
                    meta = getattr(self, "_player_header_meta", None)
                    if not settings_only and meta is not None and not meta.get("placeholder"):
                        from steempeg.ui.player_header_layout import (
                            refresh_player_header_text,
                            store_player_header_meta,
                        )

                        store_player_header_meta(
                            self,
                            title=str(meta.get("title") or ""),
                            date=str(meta.get("date") or ""),
                            time=str(meta.get("time") or ""),
                            duration=duration_str or "",
                            extra=list(meta.get("extra") or ()),
                        )
                        refresh_player_header_text(self)

                    fps_match = re.search(r'\bframeRate="(\d+)(?:/\d+)?"', content)
                    if fps_match:
                        self.current_orig_fps = int(fps_match.group(1))
                    else:
                        # Prefer XML; do not spawn ffprobe on the select path.
                        self.current_orig_fps = getattr(self, "current_orig_fps", 60) or 60

                    if hasattr(self.ui, "label_fps"):
                        self.ui.label_fps.setText(f"FPS: {self.current_orig_fps}")

                    height_match = re.search(r'\bheight="(\d+)"', content)
                    width_match = re.search(r'\bwidth="(\d+)"', content)
                    # Manifest bandwidth only — no chunk glob / ffprobe on UI thread.
                    peak_mbps = mpd.peak_video_mbps_from_content(content)
                    if peak_mbps > self.current_orig_bitrate:
                        self.current_orig_bitrate = peak_mbps

                    if height_match and width_match:
                        h = int(height_match.group(1))
                        w = int(width_match.group(1))
                        unique_resolutions.add(f"{w}x{h}")
                        if h > max_height:
                            max_height = h

                    # Audio bitrate from first readable AdaptationSet (no ffprobe).
                    if all_mpds and mpd_path == all_mpds[0]:
                        orig_audio_bitrate = mpd.audio_bitrate_kbps_from_content(content)
                        self.current_orig_audio_bitrate = orig_audio_bitrate
            except Exception:
                pass

        if clip_path and hasattr(self, "_schedule_clip_folder_size_label"):
            self._schedule_clip_folder_size_label(clip_path)

        self._rebuild_audio_bitrate_combo()
        if all_mpds and not settings_only:
            self._schedule_real_audio_bitrate(all_mpds[0])

        if not settings_only and hasattr(self, "update_clip_open_loading_progress"):
            self.update_clip_open_loading_progress(40)

        if unique_resolutions:
            res_text = ", ".join(sorted(list(unique_resolutions)))
            audio_kbps = getattr(self, "current_orig_audio_bitrate", 192)
            self.ui.orig_res_label.setText(f"Original resolution: {res_text}")
            if hasattr(self.ui, "label_vbitrate"):
                self.ui.label_vbitrate.setText(
                    _source_vbitrate_label(getattr(self, "current_orig_bitrate", 0))
                )
            if hasattr(self.ui, "label_abitrate"):
                self.ui.label_abitrate.setText(f"Audio Bitrate: {audio_kbps} kbps")
        else:
            self.ui.orig_res_label.setText("Original resolution: Unknown")
            if hasattr(self.ui, "label_vbitrate"):
                self.ui.label_vbitrate.setText(
                    _source_vbitrate_label(getattr(self, "current_orig_bitrate", 0))
                )
            if hasattr(self.ui, "label_abitrate"):
                self.ui.label_abitrate.setText("Audio Bitrate: Unknown")
            max_height = 1080

        self.current_orig_height = max_height

        if hasattr(self.ui, "combo_quality"):
            self._rebuild_quality_preset_combo(
                max_height=max_height,
                preserve_text=current_quality if preserve_ui_selection else "",
            )

        if hasattr(self.ui, "combo_fps"):
            fps_combo = self.ui.combo_fps
            fps_combo.blockSignals(True)
            try:
                fps_combo.clear()
                fps_val = getattr(self, "current_orig_fps", 60)
                fps_combo.addItem(f"{fps_val} FPS (Original)")

                # The source rate already has its own Original row.
                for target in (60, 30, 15):
                    if target == fps_val:
                        continue
                    fps_combo.addItem(f"{target} FPS")
                    if target > fps_val:
                        idx = fps_combo.count() - 1
                        set_combo_item_enabled(
                            fps_combo,
                            idx,
                            False,
                            tooltip=f"Source is {fps_val} FPS — cannot upscale to {target} FPS.",
                        )

                fps_combo.insertSeparator(fps_combo.count())
                fps_combo.addItem("⚙️ Custom FPS...")
                fps_combo.setCurrentIndex(0)

                if preserve_ui_selection and current_fps:
                    index = find_enabled_combo_text(fps_combo, current_fps)
                    if index >= 0:
                        fps_combo.setCurrentIndex(index)
            finally:
                fps_combo.blockSignals(False)
            self.update_bitrate_options()

        if preserve_ui_selection and current_bitrate and hasattr(self.ui, "combo_bitrate"):
            index = find_enabled_combo_text(self.ui.combo_bitrate, current_bitrate)
            if index >= 0:
                self.ui.combo_bitrate.blockSignals(True)
                try:
                    self.ui.combo_bitrate.setCurrentIndex(index)
                finally:
                    self.ui.combo_bitrate.blockSignals(False)
        self._sync_custom_combo_overlays()

        if not settings_only:
            self.ui.btn_start.setEnabled(True)
            if not getattr(self, "_bulk_settings_apply", False):
                self.update_final_setup()
        # Enforce audio-track availability (disables audio choices for video-only clips).
        self._sync_original_audio_controls()
        self.refresh_output_format_availability()
        if not settings_only and hasattr(self, "refresh_player_header_info"):
            self.refresh_player_header_info(has_clip=True)

    def _quality_combo_item_meta(self, index: int = -1) -> dict:
        """UserRole payload for a Quality Preset combo row."""
        combo = getattr(self.ui, "combo_quality", None)
        if combo is None:
            return {}
        idx = int(index) if index is not None and int(index) >= 0 else combo.currentIndex()
        if idx < 0 or idx >= combo.count():
            return {}
        raw = combo.itemData(idx, Qt.ItemDataRole.UserRole)
        return dict(raw) if isinstance(raw, dict) else {}

    def _add_quality_combo_item(
        self,
        text: str,
        *,
        kind: str,
        name: str = "",
        height: int | None = None,
        enabled: bool = True,
    ) -> int:
        from steempeg.render.quality_presets import quality_item_meta
        from steempeg.ui.widgets.combo_chrome import set_combo_item_enabled

        combo = self.ui.combo_quality
        combo.addItem(text)
        idx = combo.count() - 1
        combo.setItemData(
            idx,
            quality_item_meta(kind=kind, name=name, height=height),
            Qt.ItemDataRole.UserRole,
        )
        if not enabled:
            set_combo_item_enabled(combo, idx, False)
        if kind == "header":
            from PySide6.QtCore import QSize

            # Beat popup QSS min-height so captions stay tight.
            combo.setItemData(idx, QSize(0, 20), Qt.ItemDataRole.SizeHintRole)
        return idx

    def _rebuild_quality_preset_combo(
        self, *, max_height: int = 0, preserve_text: str = ""
    ) -> None:
        """Fill Video Settings Quality Preset: Standard ladder + Custom recipes.

        Standard resolution rows are capped to the source height — never offer
        2160p/4320p (or any taller step) when the clip is e.g. 1440p. Missing
        height must not expand to the full Goddess ladder (that was the bug).
        """
        from steempeg.render.export_presets import (
            list_preset_names,
            load_favourite_names,
            load_presets_map,
        )
        from steempeg.render.quality_presets import (
            KIND_CUSTOM,
            KIND_HEADER,
            KIND_STANDARD,
            KIND_TARGET,
            TARGET_FILE_SIZE_LABEL,
            build_quality_presets,
        )
        from steempeg.ui.widgets.combo_chrome import install_quality_section_header_delegate
        from steempeg.ui.widgets.quality_preset_dual_popup import (
            install_quality_preset_dual_popup,
        )

        combo = getattr(self.ui, "combo_quality", None)
        if combo is None:
            return

        install_quality_section_header_delegate(combo)
        install_quality_preset_dual_popup(combo)

        want = (preserve_text or "").strip()
        want_custom = ""
        # If the live selection is a Custom row, keep that recipe selected.
        cur_meta = self._quality_combo_item_meta()
        if cur_meta.get("kind") == KIND_CUSTOM and cur_meta.get("name"):
            want_custom = str(cur_meta.get("name") or "")

        # Prefer explicit arg, else last known clip height.
        src_h = int(max_height or 0) or int(
            getattr(self, "current_orig_height", 0) or 0
        )
        # Unknown source → conservative 1080 ladder (same as populate fallback),
        # never ``None`` (that used to dump 4320p/2160p for every clip).
        ladder_h = src_h if src_h > 0 else 1080
        reencode = is_original_reencode_text(want)
        if want and not is_direct_copy_text(want) and not reencode:
            reencode = any(
                is_original_reencode_text(combo.itemText(i)) for i in range(combo.count())
            )

        combo.blockSignals(True)
        combo.clear()
        combo.setIconSize(QSize(16, 16))
        self.all_qualities = build_quality_presets(ladder_h)

        from steempeg.ui.icon_assets import quality_preset_combo_icon

        self._add_quality_combo_item(
            "Standard",
            kind=KIND_HEADER,
            enabled=False,
        )
        source_index = self._add_quality_combo_item("", kind=KIND_STANDARD, name="original")
        self._set_source_quality_row(source_index, reencode, src_h)
        for preset_name, preset_height in self.all_qualities:
            std_idx = self._add_quality_combo_item(
                preset_name,
                kind=KIND_STANDARD,
                name=preset_name,
                height=preset_height,
            )
            combo.setItemIcon(
                std_idx,
                quality_preset_combo_icon(preset_name, height=preset_height, size=16),
            )

        # Custom column: Target (built-in hybrid) + saved recipes.
        self._add_quality_combo_item(
            "Custom",
            kind=KIND_HEADER,
            enabled=False,
        )
        self._add_quality_combo_item(
            TARGET_FILE_SIZE_LABEL,
            kind=KIND_TARGET,
            name="target",
        )

        custom_names: list[str] = []
        presets_map: dict = {}
        try:
            custom_names = list_preset_names(self.load_user_settings)
            fav_set = set(load_favourite_names(self.load_user_settings))
            presets_map = load_presets_map(self.load_user_settings) or {}
        except Exception:
            custom_names = []
            fav_set = set()
            presets_map = {}

        for name in custom_names:
            label = f"★ {name}" if name in fav_set else name
            custom_idx = self._add_quality_combo_item(
                label,
                kind=KIND_CUSTOM,
                name=name,
            )
            recipe = presets_map.get(name)
            recipe_q = str((recipe or {}).get("quality") or "") if isinstance(recipe, dict) else ""
            if recipe_q:
                combo.setItemIcon(custom_idx, quality_preset_combo_icon(recipe_q, size=16))

        # Restore selection: prefer Custom recipe, else matching Standard text.
        # Drop preserved labels taller than the source (stale 4320p after a 1440 clip).
        restored = False
        if want_custom:
            for i in range(combo.count()):
                meta = combo.itemData(i, Qt.ItemDataRole.UserRole)
                if (
                    isinstance(meta, dict)
                    and meta.get("kind") == KIND_CUSTOM
                    and meta.get("name") == want_custom
                ):
                    combo.setCurrentIndex(i)
                    restored = True
                    break
        if not restored and want:
            index = (
                source_index if is_direct_copy_text(want) or is_original_reencode_text(want)
                else find_enabled_combo_text(combo, want)
            )
            if index >= 0:
                meta = combo.itemData(index, Qt.ItemDataRole.UserRole)
                row_h = (
                    int(meta.get("height") or 0)
                    if isinstance(meta, dict)
                    else 0
                )
                if row_h <= 0 or src_h <= 0 or row_h <= src_h:
                    combo.setCurrentIndex(index)
                    restored = True
        if not restored:
            # First enabled Standard row (skip header).
            for i in range(combo.count()):
                meta = combo.itemData(i, Qt.ItemDataRole.UserRole)
                if isinstance(meta, dict) and meta.get("kind") == KIND_STANDARD:
                    combo.setCurrentIndex(i)
                    break

        combo.setMaxVisibleItems(max(8, min(24, combo.count())))
        combo.blockSignals(False)
        self.update_bitrate_options()
        self.on_quality_mode_changed(combo.currentText())

    def _set_source_quality_row(self, index: int, reencode: bool, height: int) -> None:
        from steempeg.ui.icon_assets import quality_preset_combo_icon

        combo = self.ui.combo_quality
        combo.setIconSize(QSize(16, 16))
        label = original_reencode_label(height) if reencode else original_quality_label(height)
        combo.setItemIcon(
            index,
            quality_preset_combo_icon(label, is_reencode=reencode, size=16),
        )
        combo.setItemText(index, label)

    def select_source_quality(self, text: str) -> bool:
        reencode = is_original_reencode_text(text)
        if not reencode and not is_direct_copy_text(text):
            return False
        combo = self.ui.combo_quality
        for index in range(combo.count()):
            if self._quality_combo_item_meta(index).get("name") == "original":
                height = int(getattr(self, "current_orig_height", 0) or 0)
                self._set_source_quality_row(index, reencode, height)
                combo.setCurrentIndex(index)
                return True
        return False

    def on_reencode_toggled(self, enabled: bool) -> None:
        index = self.ui.combo_quality.currentIndex()
        if self._quality_combo_item_meta(index).get("name") == "original":
            height = int(getattr(self, "current_orig_height", 0) or 0)
            self._set_source_quality_row(index, enabled, height)
            self._mark_output_preset_custom()

    def _sync_reencode_toggle(self, text: str) -> None:
        toggle = getattr(self.ui, "check_reencode", None)
        if toggle is None:
            return
        source = self._quality_combo_item_meta().get("name") == "original"
        enabled = source and self.ui.combo_quality.isEnabled() and not getattr(
            self, "_is_rendering", False
        )
        was_blocked = toggle.blockSignals(True)
        copy = is_direct_copy_text(text)
        toggle.setChecked(not copy and bool(text))
        toggle.blockSignals(was_blocked)
        toggle.setEnabled(enabled)
        self.ui.label_reencode.setEnabled(enabled)
        smart = getattr(self.ui, "check_smart_renderer", None)
        if smart is not None:
            smart.setEnabled(copy and self.ui.combo_quality.isEnabled())

    def on_quality_preset_combo_changed(self, text: str = "") -> None:
        """Video Settings Quality Preset: Standard ladder vs apply Custom recipe."""
        if getattr(self, "_bulk_settings_apply", False):
            return
        if getattr(self, "_quality_combo_applying_custom", False):
            return
        meta = self._quality_combo_item_meta()
        kind = str(meta.get("kind") or "")
        if kind == "header":
            return
        if kind == "custom":
            name = str(meta.get("name") or "").strip()
            if not name:
                return
            self._quality_combo_applying_custom = True
            try:
                self.apply_export_preset_to_panel(name)
            finally:
                self._quality_combo_applying_custom = False
            return
        # Standard / Target — leave custom-canon mode (checkmark drops).
        self._clear_active_custom_preset()
        self.update_bitrate_options()
        self.on_quality_mode_changed(text or self.ui.combo_quality.currentText())

    def apply_standard_quality_to_panel(self, label: str) -> None:
        """Presets manager → Apply a Standard ladder row onto Video Settings."""
        from steempeg.render.quality_presets import KIND_STANDARD, KIND_TARGET
        from steempeg.ui.widgets.preset_apply_button import preset_apply_state

        label = (label or "").strip()
        if not label:
            return
        self._clear_active_custom_preset()
        combo = getattr(self.ui, "combo_quality", None)
        if combo is None:
            return
        # Ensure combo has current ladder (may be empty before first clip).
        if combo.count() <= 0:
            self._rebuild_quality_preset_combo(
                max_height=int(getattr(self, "current_orig_height", 0) or 0),
            )
        for i in range(combo.count()):
            meta = combo.itemData(i, Qt.ItemDataRole.UserRole)
            if not isinstance(meta, dict):
                continue
            if meta.get("kind") not in (KIND_STANDARD, KIND_TARGET):
                continue
            if combo.itemText(i) == label:
                combo.setCurrentIndex(i)
                self.on_quality_preset_combo_changed(label)
                self._set_preset_status(f"Applied standard “{label}” to Video Settings.")
                preset_apply_state(self).mark(("standard", label))
                return
        # Fallback: set by text match (Original height suffix may differ).
        if self.select_source_quality(label):
            return
        idx = find_enabled_combo_text(combo, label)
        if idx >= 0:
            combo.setCurrentIndex(idx)
            self.on_quality_preset_combo_changed(combo.itemText(idx))
            self._set_preset_status(
                f"Applied standard “{combo.itemText(idx)}” to Video Settings."
            )
            preset_apply_state(self).mark(("standard", combo.itemText(idx)))

    def update_quality_options(self):
        """ Reads the clip's XML data and prepares the UI for the render settings """
        state = getattr(self, "_preset_row_apply_state", None)
        if state is not None:
            state.clear()
        if getattr(self, "_library_panel_mode", "clips") == "rendered":
            clip_path = self._resolve_export_clip_path()
            if clip_path and self._is_rendered_export_path(clip_path):
                self._populate_quality_options_for_file(clip_path)
                self.update_final_setup()
                self._update_start_button_label()
                return
            if clip_path:
                self._populate_quality_options_for_clip(clip_path)
                self.update_final_setup()
                self._update_start_button_label()
                return
            self._restore_header_from_library_selection()
            self._sync_start_render_enabled()
            return
        if getattr(self, '_grid_select_in_progress', False):
            return
        if not hasattr(self.ui, 'table_clips'): return
        selected_row = self.ui.table_clips.currentRow()
        if selected_row < 0:
            clip_path = self._resolve_export_clip_path()
            if clip_path:
                self._populate_quality_options_for_clip(clip_path)
                self.update_final_setup()
                self._update_start_button_label()
                return
            self.ui.source_label.setText("Source:")
            self.ui.orig_res_label.setText("Original Resolution:")
            # Set default empty states for our new widgets
            if hasattr(self.ui, 'label_vbitrate'): self.ui.label_vbitrate.setText("Video Bitrate:")
            if hasattr(self.ui, 'label_abitrate'): self.ui.label_abitrate.setText("Audio Bitrate:")
            self.update_playback_badge()
            self._sync_start_render_enabled()
            return
        if hasattr(self, 'grid_clips'):
            selected_rows = {
                idx.row() for idx in self.ui.table_clips.selectionModel().selectedRows()
            }
            grid_rows = {
                item.data(Qt.UserRole)
                for item in self.grid_clips.selectedItems()
                if item.data(Qt.UserRole) is not None
            }
            # Grid-originated selects already mirrored the table — skip a full
            # setSelected walk (O(n) on large libraries) on every open.
            if grid_rows != selected_rows:
                self.grid_clips.blockSignals(True)
                for i in range(self.grid_clips.count()):
                    item = self.grid_clips.item(i)
                    row = item.data(Qt.UserRole)
                    item.setSelected(row in selected_rows)
                    if row == selected_row:
                        self.grid_clips.scrollToItem(item)
                self.grid_clips.blockSignals(False)
                if hasattr(self, '_sync_grid_card_visuals'):
                    self._sync_grid_card_visuals()
            elif selected_row >= 0:
                for item in self.grid_clips.selectedItems():
                    if item.data(Qt.UserRole) == selected_row:
                        self.grid_clips.scrollToItem(item)
                        break

        # Multi-select (Ctrl/Shift) builds a SET — don't thrash the preview on every click.
        from PySide6.QtWidgets import QApplication
        if QApplication.keyboardModifiers() & (
            Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier
        ):
            self.update_playback_badge()
            self._update_start_button_label()
            return

        if self._queue_is_active():
            clip_path = self.ui.table_clips.item(selected_row, 0).data(Qt.UserRole)
            self._handle_clips_manager_selection_with_queue(clip_path, selected_row)
            return

        self._flush_current_trim_state()
        clip_path = self.ui.table_clips.item(selected_row, 0).data(Qt.UserRole)
        if hasattr(self, "_is_valid_clip_path") and not self._is_valid_clip_path(clip_path):
            logging.warning("Ignored invalid clip selection: %s", clip_path)
            return
        # Warm remux cache while Source Info fills (Linux).
        if hasattr(self, "_prefetch_clip_playback_media"):
            self._prefetch_clip_playback_media(clip_path)
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        self._saved_rendered_selection_path = ""
        prev_preview = getattr(self, "_preview_clip_path", None)
        self._preview_clip_path = clip_path
        self._rendered_media_path = None
        self._active_play_media_path = None
        # While Left with jobs kept, keep diversion so Resume does not snap the
        # header back to Ready #1 while this clip is still playing.
        has_jobs = bool(getattr(self, "render_queue", None)) and len(self.render_queue) > 0
        self._queue_library_preview_diversion = bool(
            has_jobs and getattr(self, "_queue_scheme_deferred", False)
        )
        if self._is_export_clip_path(clip_path):
            self._last_export_clip_path = os.path.normpath(clip_path)
        session = self._session_state_for_clip(clip_path)

        game_item = self.ui.table_clips.item(selected_row, 0)
        game_name = game_item.text()
        # Col 2 = ``date\\ntime``; col 3 = duration (not clock time).
        clip_date = self.ui.table_clips.item(selected_row, 2)
        clip_dur = self.ui.table_clips.item(selected_row, 3)
        date_text = clip_date.text() if clip_date else ""
        duration_text = clip_dur.text() if clip_dur else ""

        if hasattr(self, "custom_text_label"):
            from steempeg.ui.player_header_layout import (
                set_player_header_game_text,
                split_clip_date_cell,
            )

            date_part, time_part = split_clip_date_cell(date_text)
            set_player_header_game_text(
                self,
                game_name,
                date=date_part,
                time=time_part,
                duration=duration_text,
            )
        self._set_player_header_game_icon(clip_path=clip_path)

        self._selected_queue_job_id = None
        # Play first — Source Info / quality populate deferred off the open stack.
        self.generate_and_play_preview(clip_path, trim_restore=session)
        same_clip = bool(
            prev_preview
            and hasattr(self, "_norm_clip_path_key")
            and self._norm_clip_path_key(prev_preview) == self._norm_clip_path_key(clip_path)
        )
        self._schedule_quality_populate_after_open(
            clip_path, session, preserve_ui_selection=same_clip
        )
        self._update_start_button_label()
        if hasattr(self, "_schedule_persist_library_ui_state"):
            self._schedule_persist_library_ui_state()
        elif hasattr(self, "_persist_library_ui_state"):
            self._persist_library_ui_state()

    def _schedule_quality_populate_after_open(
        self, clip_path: str, session=None, *, preserve_ui_selection: bool = False
    ) -> None:
        """Fill Source Info / quality combos after first frame (keeps open responsive)."""
        self._clips_quality_gen = getattr(self, "_clips_quality_gen", 0) + 1
        gen = self._clips_quality_gen
        self._pending_quality_populate = (
            gen, clip_path, session, bool(preserve_ui_selection)
        )
        self._sync_start_render_enabled()
        if self._is_render_settings_panel_visible():
            self._schedule_visible_render_settings_populate()
        # Already revealed / idle — flush on next tick; otherwise finish does it.
        if not getattr(self, "_awaiting_first_frame", False) and not getattr(
            self, "_is_switching", False
        ):
            QTimer.singleShot(
                0,
                lambda g=getattr(self, "_media_switch_gen", 0): self._flush_deferred_clip_open_work(
                    g
                )
                if hasattr(self, "_flush_deferred_clip_open_work")
                else None,
            )

    def _run_quality_populate_after_open(
        self, gen: int, clip_path: str, session, preserve_ui_selection: bool = False
    ) -> None:
        if gen != getattr(self, "_clips_quality_gen", 0):
            return
        if self._desktop_queue_settings_job() is not None:
            self._deferred_quality_populate = (gen, clip_path, session, preserve_ui_selection)
            return
        want = (
            self._norm_clip_path_key(clip_path)
            if hasattr(self, "_norm_clip_path_key")
            else os.path.normpath(clip_path or "")
        )
        active = getattr(self, "_preview_clip_path", None)
        active_key = (
            self._norm_clip_path_key(active)
            if active and hasattr(self, "_norm_clip_path_key")
            else (os.path.normpath(active) if active else "")
        )
        if want and active_key and want != active_key:
            return
        prev_bulk = bool(getattr(self, "_bulk_settings_apply", False))
        self._bulk_settings_apply = True
        try:
            if clip_path and self._is_rendered_export_path(clip_path):
                self._populate_quality_options_for_file(
                    clip_path, preserve_ui_selection=bool(preserve_ui_selection)
                )
            else:
                self._populate_quality_options_for_clip(
                    clip_path, preserve_ui_selection=bool(preserve_ui_selection)
                )
            if session is not None:
                # Export/settings only — trim/markers restore after duration is known.
                self._apply_export_session_state(session, silent=True)
                if isinstance(session.get("render_settings"), dict):
                    from steempeg.render.queue import settings_from_dict
                    from steempeg.ui.render_job_builder import apply_job_settings_to_ui

                    apply_job_settings_to_ui(
                        self, settings_from_dict(session["render_settings"]),
                        refresh_summary=False, restore_exact_encoder=True,
                    )
                elif is_original_reencode_text(session.get("source_quality")):
                    self.select_source_quality(session["source_quality"])
                    self.update_bitrate_options()
                    self.on_quality_mode_changed(self.ui.combo_quality.currentText())
            if not preserve_ui_selection:
                job = self._queue_job_for_preview_sync(clip_path)
                if job is not None:
                    from steempeg.ui.render_job_builder import apply_job_settings_to_ui

                    apply_job_settings_to_ui(self, job.settings)
        finally:
            self._bulk_settings_apply = prev_bulk
        self.update_final_setup()

        def _finish_post_quality(q_gen=gen, path=clip_path) -> None:
            if q_gen != getattr(self, "_clips_quality_gen", 0):
                return
            if hasattr(self, "update_playback_badge"):
                self.update_playback_badge()
            # Duration is known now — start timeline thumbs if play deferred them.
            if hasattr(self, "_maybe_start_thumbs_after_quality"):
                self._maybe_start_thumbs_after_quality(path)

        QTimer.singleShot(0, _finish_post_quality)

    def _defer_quality_populate_after_open(self, gen, clip_path, session, preserve=False):
        """Give rapid re-selection priority over rebuilding export controls."""
        pending = (gen, clip_path, session, preserve)
        self._deferred_quality_populate = pending
        self._sync_start_render_enabled()

        def populate_if_current():
            if pending is not getattr(self, "_deferred_quality_populate", None):
                return
            self._deferred_quality_populate = None
            self._run_quality_populate_after_open(*pending)

        QTimer.singleShot(240, populate_if_current)

    def _is_render_settings_panel_visible(self) -> bool:
        tabs = getattr(self.ui, "settings_tabs", None)
        if tabs is not None and tabs.isVisible():
            return True
        combo = getattr(self.ui, "combo_quality", None)
        return bool(combo is not None and combo.isVisible())

    def _schedule_visible_render_settings_populate(self) -> None:
        if self._pending_render_settings() is None:
            return
        generation = self._clips_quality_gen

        def populate_if_visible():
            if (
                generation == self._clips_quality_gen
                and self._is_render_settings_panel_visible()
            ):
                self._prepare_pending_render_settings()

        QTimer.singleShot(0, populate_if_visible)

    def _pending_render_settings(self):
        return (
            getattr(self, "_pending_quality_populate", None)
            or getattr(self, "_deferred_quality_populate", None)
        )

    def _prepare_pending_render_settings(self) -> None:
        if self._desktop_queue_settings_job() is not None:
            return
        pending = self._pending_render_settings()
        if pending is None:
            return
        self._pending_quality_populate = None
        self._deferred_quality_populate = None
        self._run_quality_populate_after_open(*pending)

    def fit_settings_tab_to_page(self, idx=None):
        """ Keep the scroll content as tall as the CURRENT settings page only.

        settings_tabs is a QTabWidget (QStackedLayout under the hood), which reports
        the height of its TALLEST page. Inside the scroll area that means short pages
        (Source Info, Export) show a phantom scrollbar over empty space. Collapsing the
        non-current pages to an Ignored size policy makes each page contribute 0 height,
        so the scroll range matches what's actually visible.
        """
        tabs = getattr(self.ui, 'settings_tabs', None)
        if tabs is None:
            return
        if idx is None:
            idx = tabs.currentIndex()
        for i in range(tabs.count()):
            page = tabs.widget(i)
            if page is None:
                continue
            if i == idx:
                page.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
            else:
                page.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Ignored)
            page.updateGeometry()
        tabs.updateGeometry()

    def _refresh_source_video_bitrate(self) -> float:
        """Return source video Mbps, re-probing from disk when the cached value is missing."""
        mbps = float(getattr(self, "current_orig_bitrate", 0) or 0)
        if mbps > 0:
            return mbps
        clip_path = self._render_settings_clip_path()
        if not clip_path:
            return 0.0
        if self._is_rendered_export_path(clip_path):
            from steempeg.ui.render_job_builder import probe_media_file_render_defaults

            defaults = probe_media_file_render_defaults(clip_path) or {}
            v = float(defaults.get("bitrate_mbps") or 0.0)
            if v > 0:
                self.current_orig_bitrate = v
                if hasattr(self.ui, "label_vbitrate"):
                    self.ui.label_vbitrate.setText(_source_vbitrate_label(v))
            return v
        peak = 0.0
        for mpd_path in self.get_all_mpd_paths(clip_path):
            v = mpd.get_video_bitrate_mbps(mpd_path)
            if v > peak:
                peak = v
        if peak > 0:
            self.current_orig_bitrate = peak
            if hasattr(self.ui, "label_vbitrate"):
                self.ui.label_vbitrate.setText(_source_vbitrate_label(peak))
        return peak

    def update_bitrate_options(self):
        """ Refreshes lists, applies FPS math visually, and freezes settings if Original is selected. """
        if not hasattr(self.ui, 'combo_bitrate') or not hasattr(self.ui, 'combo_quality'):
            return
        # Custom recipe rows apply via on_quality_preset_combo_changed — don't
        # treat the display name as a ladder quality string.
        meta = self._quality_combo_item_meta()
        if meta.get("kind") == "custom":
            return
            
        # --- SAVE CURRENT SELECTION (so it doesn't get lost when changing FPS) ---
        current_selection = self.ui.combo_bitrate.currentText()
        selected_level = current_selection.split(" - ")[0] if " - " in current_selection else ""

        self.ui.combo_bitrate.blockSignals(True)
        try:
            self.ui.combo_bitrate.clear()
            quality_text = self.ui.combo_quality.currentText()
            self._sync_original_audio_controls()

            if is_direct_copy_text(quality_text):
                source_cap_mbps = self._refresh_source_video_bitrate()
                if source_cap_mbps > 0:
                    self.ui.combo_bitrate.addItem(
                        f"{bitrate.format_video_mbps(source_cap_mbps)} (Original)"
                    )
                else:
                    self.ui.combo_bitrate.addItem("Unknown Mbps (Original)")

                self.ui.combo_bitrate.setEnabled(False)
                self.ui.combo_bitrate.setCurrentIndex(0)
                if hasattr(self.ui, 'combo_fps'):
                    self.ui.combo_fps.setCurrentIndex(0)
                    self.ui.combo_fps.setEnabled(False)
                if hasattr(self.ui, 'combo_codec'): self.ui.combo_codec.setEnabled(False)
                if hasattr(self.ui, 'combo_encoder'):
                    self._set_combo_encoder_direct_copy_mode(True)
                if hasattr(self.ui, 'combo_encode_speed'):
                    self.ui.combo_encode_speed.setEnabled(False)
            elif "Target File Size" in quality_text:
                self.ui.combo_bitrate.addItem("Auto (target size slider)")
                self.ui.combo_bitrate.setEnabled(False)
                self.ui.combo_bitrate.setCurrentIndex(0)
                if hasattr(self.ui, 'combo_fps'):
                    self.ui.combo_fps.setEnabled(True)
                if hasattr(self.ui, 'combo_codec'):
                    self.ui.combo_codec.setEnabled(True)
                if hasattr(self.ui, 'combo_encoder'):
                    self._set_combo_encoder_direct_copy_mode(False)
                if hasattr(self.ui, 'combo_encode_speed'):
                    self.ui.combo_encode_speed.setEnabled(True)
                sync_pro_bitrate_lock(self)
            else:
                self.ui.combo_bitrate.setEnabled(True)
                if hasattr(self.ui, 'combo_fps'): self.ui.combo_fps.setEnabled(True)
                if hasattr(self.ui, 'combo_codec'): self.ui.combo_codec.setEnabled(True)
                if hasattr(self.ui, 'combo_encoder'):
                    self._set_combo_encoder_direct_copy_mode(False)
                if hasattr(self.ui, 'combo_encode_speed'):
                    self.ui.combo_encode_speed.setEnabled(True)
                sync_pro_bitrate_lock(self)

                reencode = is_original_reencode_text(quality_text)
                match = re.search(r'^(\d+)p', quality_text)
                if match or reencode:
                    added_any = False

                    # Calculating the FPS Multiplier for Visuals
                    fps_multiplier = 1.0
                    fps_text = self.ui.combo_fps.currentText() if hasattr(self.ui, 'combo_fps') else "60"
                    orig_fps = getattr(self, 'current_orig_fps', 60)

                    if "Custom" in fps_text and hasattr(self, 'input_custom_fps'):
                        try: selected_fps = int(self.input_custom_fps.text())
                        except: selected_fps = orig_fps
                    else:
                        try: selected_fps = int(re.search(r'(\d+)', fps_text).group(1))
                        except: selected_fps = orig_fps

                    if selected_fps < orig_fps and orig_fps > 0:
                        fps_multiplier = selected_fps / orig_fps

                    source_cap_mbps = self._refresh_source_video_bitrate()
                    cap_label = (
                        bitrate.format_video_mbps(source_cap_mbps)
                        if source_cap_mbps > 0
                        else "unknown"
                    )
                    from steempeg.render.quality_presets import bitrate_mbps_for

                    height_px = int(match.group(1)) if match else int(
                        getattr(self, "current_orig_height", 0) or 0
                    )
                    if reencode:
                        display_val = _fmt_mbps((source_cap_mbps or 10.0) * fps_multiplier)
                        self.ui.combo_bitrate.addItem(f"Source Max - {display_val} Mbps")
                        added_any = True

                    for quality_level in ["Ultra", "High", "Medium", "Low"]:
                        preset_bitrate = bitrate_mbps_for(
                            self.steam_bitrate_presets, quality_level, height_px
                        )
                        if preset_bitrate is None:
                            continue

                        scaled_bitrate = preset_bitrate * fps_multiplier
                        display_val = _fmt_mbps(scaled_bitrate)

                        self.ui.combo_bitrate.addItem(f"{quality_level} - {display_val} Mbps")
                        idx = self.ui.combo_bitrate.count() - 1
                        if source_cap_mbps > 0 and preset_bitrate > source_cap_mbps + 0.25:
                            set_combo_item_enabled(
                                self.ui.combo_bitrate,
                                idx,
                                False,
                                tooltip=(
                                    f"Source video is {cap_label} — cannot exceed the original bitrate."
                                ),
                            )
                        else:
                            added_any = True

                    if not added_any and source_cap_mbps > 0:
                        display_val = _fmt_mbps(source_cap_mbps * fps_multiplier)
                        self.ui.combo_bitrate.addItem(f"Source Max - {display_val} Mbps")
                        added_any = True

                    self.ui.combo_bitrate.insertSeparator(self.ui.combo_bitrate.count())
                    self.ui.combo_bitrate.addItem("⚙️ Custom Bitrate...")

                    # --- RESTORING SELECTION ---
                    restored = False
                    if selected_level and selected_level not in ("⚙️", "Original"):
                        for i in range(self.ui.combo_bitrate.count()):
                            if self.ui.combo_bitrate.itemText(i).startswith(f"{selected_level} -"):
                                if set_combo_index_if_enabled(self.ui.combo_bitrate, i):
                                    restored = True
                                break
                    if not restored:
                        for i in range(self.ui.combo_bitrate.count()):
                            text = self.ui.combo_bitrate.itemText(i)
                            if text.startswith("⚙️") or not text.strip():
                                break
                            if set_combo_index_if_enabled(self.ui.combo_bitrate, i):
                                break
        finally:
            self.ui.combo_bitrate.blockSignals(False)
            self._sync_custom_combo_overlays()
        self.update_final_setup()

    def _audio_kbps_from_ui(self):
        """Resolve the selected audio bitrate (kbps) from the combo / custom field.

        Handles the "⚙️ Custom Audio..." sentinel and mute so callers never try to
        float() the emoji label (the old crash in update_final_setup).
        """
        if hasattr(self.ui, 'check_mute_audio') and self.ui.check_mute_audio.isChecked():
            return 0
        text = self.ui.combo_audio_bitrate.currentText() if hasattr(self.ui, 'combo_audio_bitrate') else "192 kbps"
        if "Custom" in text and hasattr(self, 'input_custom_abitrate'):
            try:
                val = int(self.input_custom_abitrate.text().strip())
                orig = getattr(self, 'current_orig_audio_bitrate', 192)
                return max(1, min(val, orig))
            except (ValueError, TypeError):
                return getattr(self, 'current_orig_audio_bitrate', 192)
        match = re.search(r'(\d+)', text)
        return int(match.group(1)) if match else 192

    def _audio_kbps_for_size_plan(self) -> int:
        """Conservative audio budget (kbps) for Target File Size math."""
        if hasattr(self.ui, 'check_mute_audio') and self.ui.check_mute_audio.isChecked():
            return 0
        audio_fmt = (
            self.ui.combo_audio_format.currentText()
            if hasattr(self.ui, "combo_audio_format") else "AAC"
        )
        orig = getattr(self, "current_orig_audio_bitrate", 192)
        if audio_fmt == "WAV":
            return min(1411, max(orig * 4, 384))
        if audio_fmt == "FLAC":
            return min(960, max(orig * 3, 256))
        if not audio_needs_bitrate(audio_fmt):
            return orig
        return self._audio_kbps_from_ui()

    def _resolved_fps_from_ui(self) -> int:
        fps = self.ui.combo_fps.currentText() if hasattr(self.ui, 'combo_fps') else ""
        orig_fps = getattr(self, 'current_orig_fps', 60)
        max_allowed = min(60, orig_fps)
        if "Custom" in fps and hasattr(self, 'input_custom_fps'):
            try:
                val = int(self.input_custom_fps.text().strip())
                return max(1, min(val, max_allowed))
            except (ValueError, TypeError):
                return orig_fps
        try:
            return int(re.search(r'(\d+)', fps).group(1))
        except (AttributeError, ValueError, TypeError):
            return orig_fps

    def _resolved_custom_video_mbps(self) -> float:
        """Clamped custom video Mbps (before any FPS scaling)."""
        orig_v = getattr(self, 'current_orig_bitrate', 10.0)
        if not hasattr(self, 'input_custom_vbitrate'):
            return orig_v
        try:
            val = float(self.input_custom_vbitrate.text().replace(',', '.').strip())
            return max(0.1, min(val, orig_v))
        except (ValueError, TypeError):
            return orig_v

    def _video_mbps_for_size_estimate(self, bitrate_text: str, fps_multiplier: float) -> float | None:
        if "Original" in bitrate_text:
            return None
        if "Custom" in bitrate_text:
            return self._resolved_custom_video_mbps() * fps_multiplier
        match = re.search(r'-\s*([\d.]+)\s*Mbps', bitrate_text)
        return float(match.group(1)) if match else None

    def _format_size_mb(self, size_mb: float) -> str:
        if size_mb >= 1000:
            return f"~{size_mb / 1024:.2f} GB"
        return f"~{size_mb:.1f} MB"

    def _format_trim_duration_str(self) -> str:
        job = self._desktop_queue_settings_job()
        if job is not None:
            snap = snapshot_from_settings(job.settings)
        else:
            snap = snapshot_from_settings(self._capture_trim_state())
        if snap.is_trim_mode:
            if len(snap.segments) >= 2:
                total_sec = max(0, int(snap.total_duration_ms) // 1000)
                t_h = total_sec // 3600
                t_m = (total_sec % 3600) // 60
                t_s = total_sec % 60
                dur_label = (
                    f"{t_h}:{t_m:02d}:{t_s:02d}" if t_h > 0 else f"{t_m:02d}:{t_s:02d}"
                )
                return f"✂️ {len(snap.segments)} trims · {dur_label}"
            start_ms, end_ms = snap.legacy_bounds_ms
            start_s = start_ms / 1000.0
            end_s = end_ms / 1000.0
            s_h = int(start_s // 3600)
            s_m = int((start_s % 3600) // 60)
            s_s = int(start_s % 60)
            e_h = int(end_s // 3600)
            e_m = int((end_s % 3600) // 60)
            e_s = int(end_s % 60)
            if s_h > 0 or e_h > 0:
                return (
                    f"✂️ {s_h:02d}:{s_m:02d}:{s_s:02d} - "
                    f"{e_h:02d}:{e_m:02d}:{e_s:02d}"
                )
            return f"✂️ {s_m:02d}:{s_s:02d} - {e_m:02d}:{e_s:02d}"
        if job is not None:
            return job.duration_label or str(
                timedelta(seconds=int(self._desktop_queue_settings_duration))
            )
        return getattr(self, "current_clip_duration_str", "Unknown")

    def _render_settings_duration(self) -> float:
        if self._desktop_queue_settings_job() is not None:
            return self._desktop_queue_settings_duration
        return self.get_effective_duration()

    def _schedule_update_final_setup(self, delay_ms: int = 180) -> None:
        """Debounce heavy export summary/path work while typing the output filename."""
        timer = getattr(self, "_filename_setup_timer", None)
        if timer is None:
            timer = QTimer(self.ui if hasattr(self, "ui") else None)
            timer.setSingleShot(True)
            timer.timeout.connect(self.update_final_setup)
            self._filename_setup_timer = timer
        timer.start(max(0, int(delay_ms)))

    def _on_output_filename_changed(self, _text: str = "") -> None:
        self._schedule_update_final_setup()

    def _schedule_custom_size_recalc(self, delay_ms: int = 180) -> None:
        timer = getattr(self, "_custom_size_timer", None)
        if timer is None:
            timer = QTimer(self.ui if hasattr(self, "ui") else None)
            timer.setSingleShot(True)
            timer.timeout.connect(self._run_custom_size_recalc)
            self._custom_size_timer = timer
        timer.start(max(0, int(delay_ms)))

    def _run_custom_size_recalc(self) -> None:
        text = getattr(self, "_pending_custom_size_text", "")
        if not text.strip():
            return
        try:
            target_mb = int(text)
            self.calculate_strict_target(target_mb, is_custom=True)
        except ValueError:
            pass

    def _update_trim_only_summary(self) -> bool:
        """Fast path: patch only the Clip time row while dragging trim handles."""
        summary = getattr(self.ui, "label_detailed_summary", None)
        if summary is None or not hasattr(summary, "patch_field"):
            return False
        return summary.patch_field("Clip time", self._format_trim_duration_str())

    def update_final_setup(self, *, trim_only: bool = False):
        """Dynamically updates the Detailed Summary, Size, and Save Path."""
        if getattr(self, "_bulk_settings_apply", False) and not trim_only:
            return
        editor_job = self._desktop_queue_settings_job()
        if trim_only and editor_job is not None:
            return
        if not trim_only:
            self._revalidate_active_custom_preset()
            state = getattr(self, "_preset_row_apply_state", None)
            if state is not None:
                state.revalidate()
            self._sync_start_render_icon()
        clip_path = self._render_settings_clip_path()
        # Queue encode stamps preview path without opening media — treat as idle.
        if editor_job is None and (not clip_path or not self._player_has_open_clip()):
            self._sync_queue_player_and_dash_chrome()
            if hasattr(self.ui, 'label_detailed_summary'):
                self.ui.label_detailed_summary.setText("Waiting for clip selection...")
            if hasattr(self.ui, 'label_location'):
                self.ui.label_location.setText("")
            path_row = getattr(self.ui, "output_path_row", None)
            if path_row is not None:
                path_row.hide()
            if hasattr(self, 'update_status_indicator'):
                self.update_status_indicator("Ready", "ready")
            if hasattr(self, 'btn_copy_loc'):
                self.btn_copy_loc.hide()
            # Queue can still render with no preview selection.
            self._sync_start_render_enabled()
            return

        if trim_only and self._update_trim_only_summary():
            return

        #1: Read everything from the UI
        quality = self.ui.combo_quality.currentText() if hasattr(self.ui, 'combo_quality') else ""
        fps = self.ui.combo_fps.currentText() if hasattr(self.ui, 'combo_fps') else ""
        bitrate_text = self.ui.combo_bitrate.currentText() if hasattr(self.ui, 'combo_bitrate') else ""
        codec_raw = self.ui.combo_codec.currentText() if hasattr(self.ui, 'combo_codec') else ""
        codec = codec_raw.split()[0] if codec_raw else "Unknown"
        encoder = self.ui.combo_encoder.currentText() if hasattr(self.ui, 'combo_encoder') else ""
        encode_speed = ""
        if hasattr(self.ui, "combo_encode_speed"):
            encode_speed = self.ui.combo_encode_speed.currentText()

        audio_only = self.ui.check_audio_only.isChecked() if hasattr(self.ui, 'check_audio_only') else False
        mute_audio = self.ui.check_mute_audio.isChecked() if hasattr(self.ui, 'check_mute_audio') else False
        audio_format = self.ui.combo_audio_format.currentText() if hasattr(self.ui, 'combo_audio_format') else "AAC"
        audio_bitrate = self.ui.combo_audio_bitrate.currentText() if hasattr(self.ui, 'combo_audio_bitrate') else "192 kbps"
        container = self.ui.combo_container.currentText() if hasattr(self.ui, 'combo_container') else "MP4"

        if trim_only:
            full_path = getattr(self, "current_output_file", "") or ""
        else:
            # 2. Calculate the file extension
            ext = output_extension(
                container,
                audio_only,
                audio_format,
                source_audio_codec=str(getattr(self, "_current_source_audio_codec", "") or ""),
            )

            # 3. OVERWRITE PROTECTION
            from steempeg.ui.settings_prefs import resolve_app_export_folder

            save_dir = resolve_app_export_folder(self, notify=False)
            base_filename = self.ui.input_filename.text().strip() if hasattr(self.ui, 'input_filename') else "rendered"

            lower_base = base_filename.lower()
            for e in KNOWN_OUTPUT_EXTENSIONS:
                if lower_base.endswith(e):
                    base_filename = base_filename[: -len(e)]
                    break

            avoid_norm = (
                os.path.normcase(os.path.abspath(clip_path))
                if clip_path and os.path.isfile(clip_path)
                else ""
            )
            test_path = os.path.join(save_dir, f"{base_filename}{ext}")
            counter = 1
            while os.path.exists(test_path) or (
                avoid_norm and os.path.normcase(os.path.abspath(test_path)) == avoid_norm
            ):
                test_path = os.path.join(save_dir, f"{base_filename}_{counter}{ext}")
                counter += 1

            full_path = format_display_path(test_path)
            self.current_output_file = full_path

            if hasattr(self.ui, 'label_location'):
                display_path = format_display_path(full_path)
                self.ui.label_location.setText(display_path)
            path_row = getattr(self.ui, "output_path_row", None)
            if path_row is not None:
                path_row.show()

            if hasattr(self, 'btn_copy_loc') and full_path:
                self.btn_copy_loc.show()

        # 4. Collecting texts & Smart Math
        duration = self._render_settings_duration()
        
        # Format the beautiful "Clip time: ✂️ 00:10 - 01:50" string
        duration_str = self._format_trim_duration_str()
        
        # Calculating the size using the EFFECTIVE duration
        size_str = "Unknown"
        fps_multiplier = 1.0
        selected_fps = self._resolved_fps_from_ui()
        orig_fps = getattr(self, 'current_orig_fps', 60)
        if selected_fps < orig_fps and orig_fps > 0:
            fps_multiplier = selected_fps / orig_fps

        if duration > 0:
            if audio_only:
                audio_mbps = self._audio_kbps_from_ui() / 1000.0
                size_mb = (audio_mbps * duration) / 8
                size_str = self._format_size_mb(size_mb)
            elif "Target File Size" in quality:
                if hasattr(self, 'dynamic_stops') and hasattr(self.ui, 'size_slider'):
                    target_mb = self.dynamic_stops[self.ui.size_slider.value()]
                    size_str = f"~{target_mb / 1024:.2f} GB (Target)" if target_mb >= 1000 else f"~{target_mb} MB (Target)"
            elif "Original" in bitrate_text:
                if hasattr(self, 'current_orig_bitrate') and self.current_orig_bitrate > 0:
                    # Stream copy keeps the source bitrate untouched — don't scale by
                    # fps_multiplier (a copy can't drop FPS), or the size estimate
                    # collapses the same way the bitrate label used to show "0.0".
                    orig_total_bitrate = self.current_orig_bitrate + 0.19
                    size_mb = (orig_total_bitrate * duration) / 8 
                    size_str = f"Same as original (~{size_mb / 1024:.2f} GB)" if size_mb >= 1000 else f"Same as original (~{size_mb:.1f} MB)"
                else:
                    size_str = "Same as original"
            else:
                video_bitrate = self._video_mbps_for_size_estimate(bitrate_text, fps_multiplier)
                if video_bitrate is not None:
                    audio_bitrate_val = 0 if mute_audio else self._audio_kbps_from_ui() / 1000.0
                    total_bitrate = video_bitrate + audio_bitrate_val
                    size_mb = (total_bitrate * duration) / 8
                    size_str = self._format_size_mb(size_mb)

        # 5. Smart Detailed Summary in Export Settings
        
        # --- CLEAN PARSING FOR UI DISPLAY ---
        
        # Parse Video Bitrate for UI
        video_bitrate_display = "Unknown"
        orig_v_bitrate = getattr(self, 'current_orig_bitrate', 10.0)

        if "Target File Size" in quality:
            val_mbps = getattr(self, 'custom_target_bitrate', 1500) / 1000
            scale_h = getattr(self, 'custom_target_height', -1)
            native_h = getattr(self, 'current_orig_height', 0)
            if scale_h > 0:
                res_str = f"Auto: {scale_h}p"
            elif native_h > 0:
                res_str = f"{native_h}p"
            else:
                res_str = "Original res"
            clean_mbps = int(round(val_mbps))
            video_bitrate_display = f"{clean_mbps} Mbps ({res_str})"
        elif "Custom" in bitrate_text:
            val = self._resolved_custom_video_mbps()
            # Effective Mbps after FPS scale — use _fmt_mbps so sub-1 values
            # (e.g. 0.1 @ 1 FPS → ~0.002) do not collapse to "0.0".
            video_bitrate_display = f"⚙️ {_fmt_mbps(val * fps_multiplier)} Mbps"
        elif "Original" in bitrate_text:
            # Original = stream copy: show the source Mbps only — "Original" is already
            # in the quality label; the bottom summary must not repeat "Original copy".
            orig_mbps = orig_v_bitrate
            if orig_mbps <= 0:
                m = re.search(r'([\d.]+)\s*Mbps', bitrate_text)
                if m:
                    orig_mbps = float(m.group(1))
            video_bitrate_display = (
                bitrate.format_video_mbps(orig_mbps) if orig_mbps > 0 else "—"
            )
        else:
            match = re.search(r'-\s*([\d.]+)\s*Mbps', bitrate_text)
            if match:
                video_bitrate_display = f"{_fmt_mbps(float(match.group(1)))} Mbps"

        pro_tags = [] if audio_only else pro_summary_tags(self)
        if pro_tags and pro_tags[0].startswith(("CRF", "CQ")):
            video_bitrate_display = f"Variable ({pro_tags[0]})"
            audio_mbps = 0.0 if mute_audio else self._audio_kbps_from_ui() / 1000.0
            size_str = cq_size_text(self, duration, audio_mbps)
        pro_suffix = f" · PRO: {', '.join(pro_tags)}" if pro_tags else ""

        # Parse Audio Bitrate for UI
        if audio_format in ("FLAC", "WAV", "Copy"):
            audio_bitrate_clean = "lossless / copy" if audio_format != "Copy" else "copy"
        elif "Custom" in audio_bitrate:
            val = self._audio_kbps_from_ui()
            audio_bitrate_clean = f"⚙️ {val} kbps"
        elif is_direct_copy_text(quality) and "Target File Size" not in quality and not audio_only:
            audio_bitrate_clean = "Original audio (copy)"
        else:
            # Clean up "(Original Copy)" just "192 kbps"
            audio_bitrate_clean = audio_bitrate.split('(')[0].strip() if audio_bitrate else "192 kbps"

        # Parse FPS for UI (includes the word "FPS" inside)
        if "Custom" in fps:
            val = self._resolved_fps_from_ui()
            fps_display = f"⚙️ {val} FPS"
        else:
            val_str = fps.split(' ')[0] if fps else "Unknown"
            fps_display = f"{val_str} FPS" if val_str != "Unknown" else "Unknown"

        # Clean strings
        q_clean = quality.split('(')[0].strip() if quality else "Unknown"
        enc_clean = encoder if encoder else "Unknown"
        try:
            from steempeg.core.hw_devices import (
                devices_for_encoder,
                short_gpu_display_name,
            )

            _disp, _codec = _real_encoder_from_combo(
                self.ui, getattr(self, "_saved_real_encoder", None)
            )
            _devs = devices_for_encoder(_codec, _disp)
            if len(_devs) >= 2:
                _sel = self._selected_encoder_device(_codec, _disp)
                if _sel is not None and not _sel.locked:
                    enc_clean = f"{enc_clean} · {short_gpu_display_name(_sel.name)}"
        except Exception:
            pass

        # Construct the final detailed text block 
        container_line = f"Container: {container}\n"
        if audio_only:
            detailed_text = (
                f"Clip time: {duration_str}\n"
                f"{container_line}"
                f"Format: {audio_format}\n"
                f"Sound: {audio_format}, {audio_bitrate_clean}\n"
                f"Other settings: >> EXTRACT AUDIO ONLY (NO VIDEO)\n"
                f"Est. File Size: {size_str}"
            )
        elif mute_audio:
            detailed_text = (
                f"Clip time: {duration_str}\n"
                f"{container_line}"
                f"Quality: {q_clean}\n"
                f"FPS: {fps_display}\n"
                f"Bitrate: {video_bitrate_display}\n"
                f"Codec: {codec}\n"
                f"Encoder: {enc_clean}\n"
                f"Encode speed: {encode_speed or 'Balanced'}\n"
                f"Other settings: >> NO SOUND (MUTED){pro_suffix}\n"
                f"Est. File Size: {size_str}"
            )
        elif is_direct_copy_text(quality) and "Target File Size" not in quality:
            detailed_text = (
                f"Clip time: {duration_str}\n"
                f"{container_line}"
                f"Quality: {q_clean}\n"
                f"FPS: {fps_display}\n"
                f"Bitrate: {video_bitrate_display}\n"
                f"Codec: Source video (copy)\n"
                f"Encoder: {DIRECT_COPY_ENCODER_LABEL}\n"
                f"Sound: Original audio\n"
                f"Other settings: Direct Copy\n"
                f"Est. File Size: {size_str}"
            )
        else:
            detailed_text = (
                f"Clip time: {duration_str}\n"
                f"{container_line}"
                f"Quality: {q_clean}\n"
                f"FPS: {fps_display}\n"
                f"Bitrate: {video_bitrate_display}\n"
                f"Codec: {codec}\n"
                f"Encoder: {enc_clean}\n"
                f"Encode speed: {encode_speed or 'Balanced'}\n"
                f"Sound: {audio_format}, {audio_bitrate_clean}\n"
                f"Other settings: Normal Render{pro_suffix}\n"
                f"Est. File Size: {size_str}"
            )
            
        if hasattr(self.ui, 'label_detailed_summary'):
            self.ui.label_detailed_summary.setText(detailed_text)

        combo_valid = is_valid_output_combo(
            container,
            codec_raw,
            audio_format,
            audio_only=audio_only,
            mute_audio=mute_audio,
            stream_copy=(
                is_direct_copy_text(quality) and "Target File Size" not in quality and not audio_only
            ),
            source_video_codec=str(getattr(self, "_current_source_video_codec", "") or ""),
            source_audio_codec=str(getattr(self, "_current_source_audio_codec", "") or ""),
        )
        if hasattr(self.ui, 'btn_start') and not getattr(self, '_is_rendering', False):
            self._sync_start_render_enabled(combo_valid=combo_valid)

        # 6. Short Summary ABOVE Ready
        # Footer follows the next queue job while queue mode is active; player
        # header follows the open clip (handled elsewhere when strip_job is set).
        strip_job = self._status_strip_context_job()
        q_word = quality.split()[0] if quality.split() else "Unknown"

        game_name = "Steam Clip"
        target_icon = getattr(self, 'current_game_icon', '')
        if strip_job is not None:
            game_name = (strip_job.game_name or "").strip() or game_name
            resolved = resolve_job_game_icon_path(
                getattr(self, "cache_dir", "") or "", strip_job
            )
            if resolved:
                target_icon = resolved
        else:
            preview_path = self._current_preview_clip_path()
            if (
                preview_path
                and self._is_rendered_export_path(preview_path)
                and hasattr(self, "_resolved_rendered_meta")
            ):
                try:
                    disp_title, resolved_icon, _t, _u, _g = self._resolved_rendered_meta(
                        preview_path, os.path.basename(preview_path)
                    )
                    fallback_title = os.path.splitext(os.path.basename(preview_path))[0]
                    game_name = str(disp_title or fallback_title)
                    if resolved_icon:
                        target_icon = resolved_icon
                except Exception:
                    game_name = os.path.splitext(os.path.basename(preview_path))[0]
            elif preview_path and hasattr(self.ui, "table_clips"):
                for row in range(self.ui.table_clips.rowCount()):
                    item = self.ui.table_clips.item(row, 0)
                    if not item:
                        continue
                    row_path = item.data(Qt.UserRole)
                    if row_path and os.path.normpath(row_path) == os.path.normpath(preview_path):
                        game_name = item.text().strip()
                        break
            elif hasattr(self.ui, 'table_clips') and self.ui.table_clips.currentRow() >= 0:
                game_name = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0).text().strip()
                target_icon = getattr(self, 'current_game_icon', '')

        unknown_icon_path = get_resource_path("unknown_icon.png")
        logo_path = themed_asset_path("logo.png")
        if not target_icon or not os.path.exists(target_icon):
            target_icon = unknown_icon_path
        place_icon = target_icon
        if place_icon == unknown_icon_path or not os.path.exists(place_icon):
            place_icon = logo_path if os.path.exists(logo_path) else unknown_icon_path

        is_direct_setup = (
            is_direct_copy_text(quality) and "Target File Size" not in quality
        )
        vendor_key: str | None = None
        summary_prefix = ""
        summary_suffix = ""
        if strip_job is not None:
            text_part = format_dash_job_summary(
                game_name, getattr(strip_job, "settings", None)
            )
        elif audio_only:
            text_part = (
                f"{game_name}  >>  AUDIO ONLY: {audio_format} {audio_bitrate_clean}"
            )
        elif is_direct_setup:
            direct_head = format_direct_quality_fps(
                quality,
                fps_display,
                source_height=int(getattr(self, "current_orig_height", 0) or 0),
            )
            vendor_key = "steempeglogo"
            summary_suffix = f"{codec} (Muted)" if mute_audio else codec
            summary_prefix = (
                f"{game_name}  >>  {direct_head}  •  "
                f"{video_bitrate_display}  •  "
            )
            text_part = f"{summary_prefix}{summary_suffix}"
        else:
            enc_disp, enc_data = _real_encoder_from_combo(
                self.ui, getattr(self, "_saved_real_encoder", None)
            )
            vendor_key = encoder_vendor_logo_key(str(enc_data or ""), enc_disp or encoder)
            summary_suffix = f"{codec} (Muted)" if mute_audio else codec
            summary_prefix = (
                f"{game_name}  >>  {q_word}, {fps_display}  •  "
                f"{video_bitrate_display}  •  "
            )
            text_part = f"{summary_prefix}{summary_suffix}"

        # GIVE ORDER TO OUR NEW CSS WIDGETS
        if hasattr(self, 'bottom_text_label'):
            if strip_job is not None:
                self._apply_status_strip_summary(strip_job)
            else:
                self._apply_bottom_summary(
                    summary_prefix if vendor_key else text_part,
                    vendor_key,
                    summary_suffix if vendor_key else "",
                    full_text=text_part,
                )
                from steempeg.ui.icon_shape import (
                    ICON_SHAPE_CIRCLE,
                    shaped_game_icon_pixmap,
                )

                is_unknown_icon = (
                    os.path.basename(target_icon).lower() == "unknown_icon.png"
                )
                header_shape = ICON_SHAPE_CIRCLE if is_unknown_icon else None
                if hasattr(self, "_set_bottom_summary_icon"):
                    self._set_bottom_summary_icon(target_icon)
                elif hasattr(self, "bottom_icon_label"):
                    from steempeg.ui.icon_utils import apply_square_icon

                    self.bottom_icon_label.setStyleSheet(
                        "background: transparent; border: none;"
                    )
                    bottom_pix = QPixmap(target_icon)
                    shaped = (
                        shaped_game_icon_pixmap(bottom_pix, 24, header_shape)
                        if not bottom_pix.isNull()
                        else None
                    )
                    apply_square_icon(self.bottom_icon_label, shaped, 24)

            # Player header icon from preview only — never the queue strip job.
            if (
                hasattr(self, 'custom_text_label')
                and hasattr(self, 'custom_icon_label')
                and strip_job is None
            ):
                self._set_player_header_game_icon(icon_path=target_icon)

            # CONNECTING THE MAIN BOSS: Updating the CENTRAL plug!
            if editor_job is None and hasattr(self, 'place_logo') and hasattr(self, 'place_text'):
                from steempeg.ui.icon_shape import shaped_game_icon_pixmap
                from steempeg.ui.icon_utils import apply_square_icon

                # Pixmap only (no stylesheet image) so the game icon scales with the
                # aspect ratio kept and never overlaps the Steempeg logo underneath.
                self.place_logo.setStyleSheet("background: transparent; border: none;")
                game_pix = QPixmap(place_icon)
                shaped = (
                    shaped_game_icon_pixmap(game_pix, 80)
                    if not game_pix.isNull()
                    else None
                )
                apply_square_icon(self.place_logo, shaped, 80)
                self.place_logo.show()
                self.place_text.setText(f"Ready to play: {game_name}")
                self.place_text.setStyleSheet(
                    "color: #a0a0a0; font-size: 15px; font-weight: bold; margin-top: 15px;"
                )

        if not getattr(self, '_is_rendering', False):
            self.update_status_indicator("Ready", "ready")

        if self._queue_is_active() and self._sync_active_queue_job_from_ui():
            self.refresh_render_queue_panel(sync_splitter=False)
            if strip_job is not None and hasattr(self, "_apply_status_strip_summary"):
                self._apply_status_strip_summary(strip_job)

    def on_quality_mode_changed(self, text):
        """ Hides or shows the slider and target inputs depending on the mode """
        self._last_quality_text = text
        self._sync_reencode_toggle(text)
        is_target_mode = "Target File Size" in (text or "")

        if hasattr(self.ui, 'size_slider'):
            self.ui.size_slider.setVisible(is_target_mode)
            
        if hasattr(self, 'size_container'):
            self.size_container.setVisible(is_target_mode)
            
        if is_target_mode:
            self._ensure_fps_combo_for_target()
            self.setup_dynamic_slider()
        self._sync_original_audio_controls()
        self.refresh_output_format_availability()
        # Skip summary rebuild during bulk preset/job apply — caller runs it once.
        if is_target_mode and not getattr(self, "_bulk_settings_apply", False):
            self.update_final_setup()

    def _ensure_fps_combo_for_target(self) -> None:
        """Target mode needs a usable FPS row (blank combo broke the size plan)."""
        combo = getattr(self.ui, "combo_fps", None)
        if combo is None:
            return
        if combo.count() > 0 and (combo.currentText() or "").strip():
            return
        fps_val = int(getattr(self, "current_orig_fps", 60) or 60)
        combo.blockSignals(True)
        if combo.count() <= 0:
            combo.addItem(f"{fps_val} FPS (Original)")
        combo.setCurrentIndex(0)
        combo.setEnabled(True)
        combo.blockSignals(False)

    def init_original_help_state(self) -> None:
        """Apply the saved 'don't show again' preference to the Original warning icon."""
        btn = getattr(self.ui, "btn_quality_original_help", None)
        if btn is None:
            return
        dismissed = bool(self.load_user_settings().get("original_preset_warning_dismissed"))
        btn.setProperty("warning_dismissed", dismissed)
        sync = getattr(btn, "_sync_help", None)
        if callable(sync) and hasattr(self.ui, "combo_quality"):
            sync(self.ui.combo_quality.currentText())

    def show_original_help_popup(self) -> None:
        """Settings-styled popup anchored to Original warning when Smart Renderer is off."""
        from PySide6.QtWidgets import (
            QFrame,
            QHBoxLayout,
            QLabel,
            QMenu,
            QVBoxLayout,
            QWidget,
            QWidgetAction,
        )

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.icon_assets import warning_pixmap
        from steempeg.ui.widgets.steempeg_check import SteempegCheckBox

        smart_toggle = getattr(self.ui, "check_smart_renderer", None)
        if smart_toggle is not None and smart_toggle.isChecked():
            return

        btn = getattr(self.ui, "btn_quality_original_help", None)
        if btn is None:
            return

        pal = ut.active_palette()
        menu = QMenu(self.ui)
        menu.setStyleSheet(
            f"QMenu {{ background-color: {pal.bg_settings_panel};"
            f" border: 1px solid {pal.border_panel};"
            " border-radius: 12px; padding: 0px; }"
            " QLabel { background: transparent; }"
        )

        host = QWidget()
        host.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(host)
        lay.setContentsMargins(14, 12, 14, 12)
        lay.setSpacing(10)

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(8)

        icon_lbl = QLabel()
        warn_pix = warning_pixmap(16)
        if not warn_pix.isNull():
            icon_lbl.setPixmap(warn_pix)
        icon_lbl.setFixedSize(16, 16)

        title = QLabel("Direct Copy warning")
        title.setStyleSheet(
            "color: #ffffff; font-weight: bold; font-size: 14px;"
            " font-family: " + tok.FONT_APP + ";"
        )

        badge = QLabel("Stream Copy")
        badge.setStyleSheet(
            "background-color: rgba(230, 168, 23, 0.22); color: #e6a817;"
            " border: 2px solid #e6a817;"
            " border-radius: 7px; padding: 2px 8px;"
            " font-size: 11px; font-weight: bold;"
            " font-family: " + tok.FONT_APP + ";"
        )

        header.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        header.addWidget(badge, 0, Qt.AlignmentFlag.AlignVCenter)

        div_top = QFrame()
        div_top.setFrameShape(QFrame.Shape.NoFrame)
        div_top.setFixedHeight(1)
        div_top.setStyleSheet(f"background-color: {pal.border_subtle};")

        body = QLabel(
            "Direct Copy copies streams without full "
            "re-encoding.\n\n"
            "Smart Renderer is currently turned off — broken Steam DASH "
            "segments will not be repaired automatically. If a clip outputs "
            "with wrong duration or timeline glitches, enable Smart Renderer "
            "or switch to a standard re-encode preset such as 1440p or 1080p."
        )
        body.setWordWrap(True)
        body.setFixedWidth(340)
        body.setStyleSheet(
            "color: #9e9ea8; font-size: 13px; font-family: " + tok.FONT_APP + ";"
        )

        div_bottom = QFrame()
        div_bottom.setFrameShape(QFrame.Shape.NoFrame)
        div_bottom.setFixedHeight(1)
        div_bottom.setStyleSheet(f"background-color: {pal.border_subtle};")

        chk = SteempegCheckBox(
            "I read and understand, don't show this again",
            accent_label=False,
            font_size=12,
            label_color="#b8b8c2",
        )
        chk.setChecked(bool(btn.property("warning_dismissed")))

        def _on_toggled(checked):
            self.save_user_settings("original_preset_warning_dismissed", bool(checked))
            btn.setProperty("warning_dismissed", bool(checked))
            if checked:
                menu.close()
                btn.hide()

        chk.toggled.connect(_on_toggled)

        lay.addLayout(header)
        lay.addWidget(div_top)
        lay.addWidget(body)
        lay.addWidget(div_bottom)
        lay.addWidget(chk)

        act = QWidgetAction(menu)
        act.setDefaultWidget(host)
        menu.addAction(act)
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def on_custom_size_changed(self, text):
        """ Live updates when typing a custom MB value with idiot-proof protection """
        self._pending_custom_size_text = text
        if not text.strip():
            self.warn_size.hide()
            return

        try:
            target_mb = int(text)

            # --- Use EFFECTIVE duration for correct calculation! ---
            duration = self._render_settings_duration()
            orig_bitrate = getattr(self, 'current_orig_bitrate', 10)
            orig_mb = bitrate.estimate_source_mb(
                duration, orig_bitrate, self._audio_kbps_for_size_plan()
            )

            # Idiot-proof protection lol
            if target_mb < 1:
                self.warn_size.setToolTip("Oops! Minimum size is 1 MB, otherwise the video will turn to dust")
                self.warn_size.show()
            elif target_mb > orig_mb:
                self.warn_size.setToolTip(f"No need to inflate the file! Maximum for this clip: {orig_mb} MB.\n The program will automatically cap the value to this limit.")
                self.warn_size.show()
            else:
                self.warn_size.hide()

            self._schedule_custom_size_recalc()
        except Exception:
            self.warn_size.hide()

    def refresh_slider_if_needed(self):
        """ Updates the monkeymeter if the user has switched FPS """
        if hasattr(self.ui, 'size_slider') and self.ui.size_slider.isVisible():
            self.on_slider_moved(self.ui.size_slider.value())

    def setup_dynamic_slider(self):
        """ Generates strict slider steps and adds Lossless & Custom modes """
        duration = float(self._render_settings_duration() or 0)
        if duration <= 0 and self._desktop_queue_settings_job() is None:
            duration = float(getattr(self, "current_clip_duration_sec", 0) or 0)
        if duration <= 0:
            # Still no duration — don't leave the Designer "Target Size" stub,
            # and don't leave dynamic_stops unset (slider moves would crash).
            self.dynamic_stops = [10, 25, 50, 100, -1]
            if hasattr(self.ui, "size_slider"):
                self.ui.size_slider.blockSignals(True)
                self.ui.size_slider.setMinimum(0)
                self.ui.size_slider.setMaximum(len(self.dynamic_stops) - 1)
                self.ui.size_slider.setValue(0)
                self.ui.size_slider.blockSignals(False)
            if hasattr(self.ui, "label_target_size"):
                self.ui.label_target_size.setText(
                    "Target: <b>— MB</b><br>"
                    "Quality: <span style='color:#aaaaaa'><b>"
                    "Need clip duration — open a clip / wait for load"
                    "</b></span>"
                )
            return

        # Dynamically calculate the maximum MB for the current trimmed duration
        orig_mb = bitrate.estimate_source_mb(
            duration,
            getattr(self, 'current_orig_bitrate', 10),
            self._audio_kbps_for_size_plan(),
        )

        anchors = [10, 25, 50, 100, 250, 500, 750, 1000, 1500, 2000, 3000, 4000, 5000]
        self.dynamic_stops = [size for size in anchors if size < orig_mb]

        self.dynamic_stops.append(int(orig_mb))  # Lossless
        self.dynamic_stops.append(-1)  # Custom

        self.ui.size_slider.blockSignals(True)
        self.ui.size_slider.setMinimum(0)
        self.ui.size_slider.setMaximum(len(self.dynamic_stops) - 1)
        # Always snap to the new Lossless value when the trim changes
        self.ui.size_slider.setValue(len(self.dynamic_stops) - 2)
        self.ui.size_slider.blockSignals(False)

        self.on_slider_moved(self.ui.size_slider.value())

    def calculate_strict_target(self, target_mb, is_lossless=False, is_custom=False):
        """Read the controls, run the bitrate math, show the result."""
        self.custom_target_lossless = bool(is_lossless)
        try:
            requested_mb = int(target_mb)
        except (TypeError, ValueError):
            requested_mb = 0
        # Lossless means "this clip's own size", so the megabyte number is not reused.
        self.custom_target_mb = 0 if is_lossless else max(0, requested_mb)
        duration = float(self._render_settings_duration() or 0)
        if duration <= 0 and self._desktop_queue_settings_job() is None:
            duration = float(getattr(self, "current_clip_duration_sec", 0) or 0)
        if duration <= 0:
            if hasattr(self.ui, "label_target_size"):
                self.ui.label_target_size.setText(
                    f"Target: <b>{int(target_mb)} MB</b><br>"
                    "Quality: <span style='color:#aaaaaa'><b>"
                    "Need clip duration — open a clip / wait for load"
                    "</b></span>"
                )
            return

        # --- read inputs from the UI ---
        orig_video_mbps = getattr(self, 'current_orig_bitrate', 10)

        audio_kbps = self._audio_kbps_for_size_plan()

        fps_text = self.ui.combo_fps.currentText() if hasattr(self.ui, 'combo_fps') else "60"
        fps = self._resolved_fps_from_ui() if "Custom" in fps_text else None
        if fps is None:
            try:
                fps = int(re.search(r'(\d+)', fps_text).group(1))
            except (AttributeError, ValueError, TypeError):
                fps = getattr(self, 'current_orig_fps', 60)

        # --- run the pure math ---
        native_height = getattr(self, 'current_orig_height', 0)
        plan = bitrate.plan_bitrate(duration, orig_video_mbps, target_mb, audio_kbps, fps,
                                    is_lossless=is_lossless, is_custom=is_custom,
                                    native_height=native_height)
        if plan is None:
            if hasattr(self.ui, "label_target_size"):
                self.ui.label_target_size.setText(
                    f"Target: <b>{int(target_mb)} MB</b><br>"
                    "Quality: <span style='color:#aaaaaa'><b>"
                    "Could not plan bitrate — check duration / FPS"
                    "</b></span>"
                )
            return

        # --- show the result ---
        self.custom_target_height = plan.height
        self.custom_target_bitrate = plan.video_kbps
        custom_tag = "⚙️ Custom " if is_custom else ""
        mbit = _format_mbit(plan.video_kbps)
        self.ui.label_target_size.setText(
            f"Target: <b>{custom_tag}{plan.target_mb} MB</b> | Safe Bitrate: <b>{mbit}</b><br>"
            f"Quality: <span style='color:{plan.color}'><b>{plan.label}</b></span>"
        )
        self.update_final_setup()

    def on_slider_moved(self, index):
        """ Handles slider logic and reveals custom input if needed """
        stops = getattr(self, "dynamic_stops", None)
        if not stops:
            return
        try:
            index = int(index)
        except (TypeError, ValueError):
            return
        if index < 0 or index >= len(stops):
            return
        target_mb = stops[index]

        if target_mb == -1:
            self.input_custom_size.show()
            if self.input_custom_size.text():
                self.on_custom_size_changed(self.input_custom_size.text())
            else:
                self.ui.label_target_size.setText("Target: <b>--- MB</b> (Type specific size)<br>Quality: <span style='color:#aaaaaa'><b>Waiting for input...</b></span>")
        else:
            self.input_custom_size.hide()
            if hasattr(self, 'warn_size'): self.warn_size.hide()
            self.calculate_strict_target(target_mb, is_lossless=(index == len(stops) - 2))

    def validate_custom_fps(self, text):
        """ Validates FPS input and shows warning icon if boundaries are exceeded """
        if not text.strip():
            self.warn_fps.hide()
            self._schedule_update_final_setup()
            return
            
        try:
            val = int(text)
            orig_fps = getattr(self, 'current_orig_fps', 60)
            max_allowed = min(60, orig_fps)
            
            if val > max_allowed:
                self.warn_fps.setToolTip(f"The maximum FPS of the original video is {max_allowed} FPS. Higher values will be capped!")
                self.warn_fps.show()
            elif val < 1:
                self.warn_fps.setToolTip("FPS cannot be less than 1.")
                self.warn_fps.show()
            else:
                self.warn_fps.hide()
        except Exception:
            self.warn_fps.hide()

        self._schedule_update_final_setup()

    def validate_custom_vbitrate(self, text):
        """ Validates video bitrate input and shows warning icon if boundaries are exceeded """
        if not text.strip():
            self.warn_vbitrate.hide()
            self._schedule_update_final_setup()
            return
            
        try:
            val = float(text.replace(',', '.'))
            orig_v_bitrate = getattr(self, 'current_orig_bitrate', 10.0)
            
            if val > orig_v_bitrate:
                self.warn_vbitrate.setToolTip(
                    f"The maximum bitrate of the original video is "
                    f"{bitrate.format_video_mbps(orig_v_bitrate)}. Higher values will be capped!"
                )
                self.warn_vbitrate.show()
            elif val < 0.1:
                self.warn_vbitrate.setToolTip("Video bitrate cannot be less than 0.1 Mbps.")
                self.warn_vbitrate.show()
            else:
                self.warn_vbitrate.hide()
        except Exception:
            self.warn_vbitrate.hide()

        self._schedule_update_final_setup()

    def validate_custom_abitrate(self, text):
        """ Validates audio bitrate input and shows warning icon if boundaries are exceeded """
        if not text.strip():
            self.warn_abitrate.hide()
            self._schedule_update_final_setup()
            return
            
        try:
            val = int(text)
            orig_a_bitrate = getattr(self, 'current_orig_audio_bitrate', 192)
            
            if val > orig_a_bitrate:
                self.warn_abitrate.setToolTip(f"The maximum audio bitrate of the original file is {orig_a_bitrate} kbps. Higher values will be capped!")
                self.warn_abitrate.show()
            elif val < 1:
                self.warn_abitrate.setToolTip("Audio bitrate cannot be less than 1 kbps.")
                self.warn_abitrate.show()
            else:
                self.warn_abitrate.hide()
        except Exception:
            self.warn_abitrate.hide()

        self._schedule_update_final_setup()
