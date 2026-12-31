"""Build and resolve render jobs from the live settings UI."""
from __future__ import annotations

import logging
import os
import re
from fractions import Fraction
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Optional

from PySide6.QtCore import Qt

from steempeg.core.dash import discovery, mpd
from steempeg.core import capabilities
from steempeg.render.bitrate import format_video_mbps
from steempeg.render.encode_speed import normalize_encode_speed
from steempeg.render.pro_encoding import keyint_frames, normalize_rate_control
from steempeg.ui.settings_prefs import resolve_app_export_folder
from steempeg.ui.render_pro_controls import (
    apply_pro_fields_to_ui,
    refresh_pro_controls,
    snapshot_pro_fields,
)
from steempeg.ui.widgets.combo_chrome import set_combo_index_if_enabled
from steempeg.render.output_formats import (
    is_original_video_export,
    preferred_stream_copy_container,
    resolve_video_encoder,
)
from steempeg.render.quality_presets import is_direct_copy_text, is_original_reencode_text
from steempeg.render.queue import (
    RenderJob,
    RenderJobSettings,
    ResolvedRenderParams,
    game_icon_path_for_clip,
)


def _set_combo_text(combo, text: str) -> None:
    if not combo or not text:
        return
    idx = combo.findText(text)
    if idx >= 0:
        combo.setCurrentIndex(idx)


def _set_video_bitrate_choice(combo, text: str) -> None:
    # A tier's Mbps label changes with source resolution and selected FPS.
    tier, separator, _ = text.partition(" - ")
    if not separator:
        _set_combo_text(combo, text)
        return
    for index in range(combo.count()):
        if combo.itemText(index).startswith(f"{tier} - "):
            if set_combo_index_if_enabled(combo, index):
                return


def _set_audio_bitrate_choice(combo, text: str) -> None:
    if "(Original)" in text:
        for index in range(combo.count()):
            if "(Original)" in combo.itemText(index):
                combo.setCurrentIndex(index)
                return
    rate = re.match(r"^(\d+\s+kbps)\b", text)
    if rate is not None:
        for index in range(combo.count()):
            label = combo.itemText(index)
            if "(Original)" not in label and label.startswith(rate[1]):
                if set_combo_index_if_enabled(combo, index):
                    return
        return
    _set_combo_text(combo, text)


def apply_job_settings_to_ui(
    app: SteempegApp,
    settings: RenderJobSettings,
    *,
    refresh_summary: bool = True,
    from_preset: bool = False,
    restore_exact_encoder: bool = False,
) -> None:
    """Restore a job's saved settings into the live settings panel.

    When ``refresh_summary`` is True (default), runs one ``update_final_setup`` at
    the end. Bulk apply blocks combo signals so Apply-preset does not fire the
    summary rebuild once per field. A named preset keeps the open clip's
    source metadata and honors an explicit software encoder choice.
    """
    ui = app.ui
    state = getattr(app, "_preset_row_apply_state", None)
    if state is not None and not getattr(app, "_applying_export_preset", False):
        state.clear()
    app.custom_target_bitrate = settings.custom_target_bitrate
    app.custom_target_height = settings.custom_target_height
    app.custom_target_mb = int(getattr(settings, "custom_target_mb", 0) or 0)
    app.custom_target_lossless = bool(getattr(settings, "custom_target_lossless", False))
    if not from_preset:
        app.current_orig_fps = settings.orig_fps
        app.current_orig_bitrate = settings.orig_video_mbps
        app.current_orig_audio_bitrate = settings.orig_audio_kbps

    if settings.save_dir:
        app.custom_destination = settings.save_dir
        # Keep the button's static label; the destination path is shown in the Output line.

    prev_bulk = bool(getattr(app, "_bulk_settings_apply", False))
    app._bulk_settings_apply = True

    blockers = []
    try:
        for name in (
            "combo_quality",
            "combo_fps",
            "combo_bitrate",
            "combo_codec",
            "combo_encoder",
            "combo_encode_speed",
            "combo_audio_format",
            "combo_audio_bitrate",
            "combo_container",
            "combo_output_preset",
            "check_audio_only",
            "check_mute_audio",
            "check_smart_renderer",
            "input_filename",
            "size_slider",
        ):
            w = getattr(ui, name, None)
            if w is not None and hasattr(w, "blockSignals"):
                blockers.append((w, w.blockSignals(True)))

        if hasattr(ui, "combo_quality") and settings.quality_text:
            select_source = getattr(app, "select_source_quality", None)
            if not callable(select_source) or not select_source(settings.quality_text):
                _set_combo_text(ui.combo_quality, settings.quality_text)
            if hasattr(app, "on_quality_mode_changed"):
                app.on_quality_mode_changed(ui.combo_quality.currentText())

        if hasattr(ui, "combo_fps") and settings.fps_text:
            _set_combo_text(ui.combo_fps, settings.fps_text)
        if hasattr(app, "input_custom_fps"):
            if "Custom" in (settings.fps_text or "") and settings.custom_fps is not None:
                app.input_custom_fps.setText(str(settings.custom_fps))
            else:
                app.input_custom_fps.clear()
        if getattr(ui, "combo_quality", None) is not None and settings.quality_text:
            if hasattr(app, "update_bitrate_options"):
                app.update_bitrate_options()

        if hasattr(ui, "combo_bitrate") and settings.bitrate_text:
            _set_video_bitrate_choice(ui.combo_bitrate, settings.bitrate_text)
        if hasattr(ui, "combo_codec") and settings.codec_text:
            _set_combo_text(ui.combo_codec, settings.codec_text)

        quality_now = ui.combo_quality.currentText() if hasattr(ui, "combo_quality") else ""
        direct_copy_active = bool(
            hasattr(ui, "combo_quality")
            and is_direct_copy_text(quality_now)
            and "Target File Size" not in (quality_now or "")
            and not settings.audio_only
        )
        if hasattr(ui, "combo_encoder") and settings.encoder_codec:
            saved = str(settings.encoder_codec)
            # Legacy sessions defaulted to libx264 even on a GPU-equipped machine.
            hw_available = any(
                (data := str(ui.combo_encoder.itemData(i, Qt.UserRole) or ""))
                and data != DIRECT_COPY_ENCODER_DATA
                and not capabilities.is_software_encoder(data)
                for i in range(ui.combo_encoder.count())
            )
            matched_pair: tuple[str, str] | None = None
            if (
                not (from_preset or restore_exact_encoder)
                and capabilities.is_software_encoder(saved)
                and hw_available
            ):
                pass  # keep the HW default from detect_gpu_and_set_encoder
            else:
                for i in range(ui.combo_encoder.count()):
                    data = str(ui.combo_encoder.itemData(i, Qt.UserRole) or "")
                    if data and data != DIRECT_COPY_ENCODER_DATA and data == saved:
                        matched_pair = (data, ui.combo_encoder.itemText(i))
                        if not direct_copy_active:
                            ui.combo_encoder.setCurrentIndex(i)
                        break
                if matched_pair is None and settings.encoder_display:
                    for i in range(ui.combo_encoder.count()):
                        data = str(ui.combo_encoder.itemData(i, Qt.UserRole) or "")
                        if (
                            data != DIRECT_COPY_ENCODER_DATA
                            and ui.combo_encoder.itemText(i) == settings.encoder_display
                        ):
                            matched_pair = (data, ui.combo_encoder.itemText(i))
                            if not direct_copy_active:
                                ui.combo_encoder.setCurrentIndex(i)
                            break
            if direct_copy_active and hasattr(app, "_set_combo_encoder_direct_copy_mode"):
                if matched_pair is not None:
                    app._saved_real_encoder = matched_pair
                app._set_combo_encoder_direct_copy_mode(True)
        elif direct_copy_active and hasattr(app, "_set_combo_encoder_direct_copy_mode"):
            app._set_combo_encoder_direct_copy_mode(True)

        if hasattr(app, "refresh_encode_speed_options"):
            app.refresh_encode_speed_options(settings.encode_speed)
        elif hasattr(ui, "combo_encode_speed") and settings.encode_speed:
            idx = ui.combo_encode_speed.findData(
                normalize_encode_speed(settings.encode_speed), Qt.UserRole
            )
            if idx >= 0:
                ui.combo_encode_speed.setCurrentIndex(idx)
        apply_pro_fields_to_ui(app, settings)

        if hasattr(ui, "check_audio_only"):
            ui.check_audio_only.setChecked(settings.audio_only)
        if hasattr(ui, "check_mute_audio"):
            ui.check_mute_audio.setChecked(settings.mute_audio)
        if hasattr(ui, "check_smart_renderer"):
            ui.check_smart_renderer.setChecked(settings.smart_renderer)
        if hasattr(ui, "combo_audio_format") and settings.audio_format:
            _set_combo_text(ui.combo_audio_format, settings.audio_format)
        if hasattr(ui, "combo_audio_bitrate") and settings.audio_bitrate_text:
            _set_audio_bitrate_choice(ui.combo_audio_bitrate, settings.audio_bitrate_text)
        if hasattr(ui, "combo_container") and settings.container_format:
            _set_combo_text(ui.combo_container, settings.container_format)
        if hasattr(ui, "combo_output_preset") and settings.output_preset:
            # User presets are not Share/Edit/Web entries — keep Custom in the mux combo.
            preset_label = settings.output_preset
            if preset_label.startswith("User:"):
                preset_label = "Custom"
            _set_combo_text(ui.combo_output_preset, preset_label)
        if hasattr(ui, "input_filename") and settings.output_basename:
            ui.input_filename.setText(settings.output_basename)

        if hasattr(ui, "size_slider"):
            ui.size_slider.setValue(settings.size_slider_index)
        # Quality changes rebuild the slider for the open clip and would keep
        # that clip's bitrate. Recompute from the saved megabyte target instead.
        if "Target File Size" in (settings.quality_text or "") and hasattr(app, "calculate_strict_target"):
            if settings.custom_target_lossless:
                app.calculate_strict_target(1, is_lossless=True)
            elif int(settings.custom_target_mb or 0) > 0:
                app.calculate_strict_target(int(settings.custom_target_mb), is_custom=True)

        br_custom = "Custom" in (settings.bitrate_text or "")
        if hasattr(app, "input_custom_vbitrate"):
            if br_custom and settings.custom_vbitrate is not None:
                app.input_custom_vbitrate.setText(str(settings.custom_vbitrate))
            else:
                app.input_custom_vbitrate.clear()

        ab_custom = "Custom" in (settings.audio_bitrate_text or "")
        if hasattr(app, "input_custom_abitrate"):
            if ab_custom and settings.custom_abitrate is not None:
                app.input_custom_abitrate.setText(str(settings.custom_abitrate))
            else:
                app.input_custom_abitrate.clear()

        # Refresh Custom overlays without emitting currentTextChanged (that used to
        # rebuild the Export summary once per combo — felt like a multi-second hitch).
        sync_custom_combo_overlays(app, emit=False)

        if hasattr(app, "_sync_original_audio_controls"):
            app._sync_original_audio_controls()
    finally:
        for w, was_blocked in blockers:
            w.blockSignals(was_blocked)
        app._bulk_settings_apply = prev_bulk

    refresh_pro_controls(app)
    if hasattr(app, "refresh_output_format_availability"):
        app.refresh_output_format_availability()
    if refresh_summary and hasattr(app, "update_final_setup"):
        app.update_final_setup()


def sync_custom_combo_overlays(app, *, emit: bool = True) -> None:
    """Refresh custom FPS/bitrate overlay visibility after programmatic combo changes."""
    from PySide6.QtWidgets import QFrame

    ui = app.ui
    pairs = (
        ("combo_fps", "input_custom_fps", "validate_custom_fps", "warn_fps"),
        ("combo_bitrate", "input_custom_vbitrate", "validate_custom_vbitrate", "warn_vbitrate"),
        (
            "combo_audio_bitrate",
            "input_custom_abitrate",
            "validate_custom_abitrate",
            "warn_abitrate",
        ),
    )
    for combo_name, input_attr, validate_attr, warn_attr in pairs:
        combo = getattr(ui, combo_name, None)
        if combo is None:
            continue
        text = combo.currentText()
        if emit:
            combo.currentTextChanged.emit(text)
            if "Custom" in text:
                edit = getattr(ui, input_attr, None)
                validate = getattr(app, validate_attr, None)
                if edit is not None and validate is not None:
                    validate(edit.text())
            continue

        is_custom = "Custom" in (text or "")
        for overlay in combo.findChildren(QFrame, "customOverlay"):
            if is_custom:
                pos = getattr(overlay, "_positioner", None)
                if pos is not None:
                    pos.reposition()
                overlay.show()
                overlay.raise_()
            else:
                overlay.hide()
        warn = getattr(ui, warn_attr, None)
        if warn is not None and not is_custom:
            warn.hide()
        if is_custom:
            edit = getattr(ui, input_attr, None)
            validate = getattr(app, validate_attr, None)
            if edit is not None and validate is not None:
                validate(edit.text())


if TYPE_CHECKING:
    from steempeg.app import SteempegApp


def find_clip_metadata(app: SteempegApp, clip_path: str) -> Optional[dict]:
    if not hasattr(app.ui, "table_clips"):
        return None
    norm = os.path.normpath(clip_path)
    table = app.ui.table_clips
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is None:
            continue
        row_path = item.data(Qt.UserRole)
        if row_path and os.path.normpath(row_path) == norm:
            # Col 2 = ``date\\ntime``; col 3 = duration (not clock time).
            date_item = table.item(row, 2)
            dur_item = table.item(row, 3)
            from steempeg.ui.player_header_layout import split_clip_date_cell

            date_part, time_part = split_clip_date_cell(
                date_item.text() if date_item else ""
            )
            return {
                "game_name": item.text(),
                "clip_date": date_part,
                "clip_time": time_part,
                "duration_label": (dur_item.text() if dur_item else "").strip(),
            }
    return None


def _salvage_mpd_paths(clip_path: str) -> list[str]:
    """Find ``session_salvage.mpd`` trees without touching Qt."""
    mpds: list[str] = []
    if not os.path.isdir(clip_path):
        return mpds
    for root, _dirs, files in os.walk(clip_path):
        if "session_salvage.mpd" in files:
            mpds.append(os.path.join(root, "session_salvage.mpd"))
    return sorted(mpds)


def _mpd_paths_for_clip(app: SteempegApp, clip_path: str) -> list[str]:
    """Resolve manifests for a clip, including cured/salvage manifests."""
    clip_path = os.path.normpath(clip_path)
    if hasattr(app, "_register_salvaged_clip") and hasattr(app, "_is_clip_cured"):
        try:
            if app._is_clip_cured(clip_path):
                app._register_salvaged_clip(clip_path)
        except Exception:
            pass
    salvage = list(getattr(app, "_salvaged_clips", {}).get(clip_path, []))
    if salvage:
        return salvage
    mpds = discovery.find_mpd_paths(clip_path)
    if mpds:
        return mpds
    return _salvage_mpd_paths(clip_path)


DIRECT_COPY_ENCODER_DATA = "__steempeg_direct_copy__"
DIRECT_COPY_ENCODER_LABEL = "Steempeg"


def _real_encoder_from_combo(
    ui: Any,
    saved: tuple[str, str] | None = None,
) -> tuple[str, str]:
    """Return ``(display_name, codec)`` from ``combo_encoder``, skipping Direct Copy placeholder."""
    combo = getattr(ui, "combo_encoder", None)
    if combo is None:
        if saved and saved[0]:
            return (saved[1], saved[0])
        return ("", "libx264")
    cur_data = combo.currentData(Qt.UserRole)
    if cur_data and str(cur_data) != DIRECT_COPY_ENCODER_DATA:
        return (combo.currentText(), str(cur_data))
    if saved and saved[0] and saved[0] != DIRECT_COPY_ENCODER_DATA:
        return (saved[1], saved[0])
    for i in range(combo.count()):
        data = combo.itemData(i, Qt.UserRole)
        if data and str(data) != DIRECT_COPY_ENCODER_DATA:
            return (combo.itemText(i), str(data))
    return ("", "libx264")


def _ui_encoder_snapshot(app: SteempegApp) -> tuple[str, str, str]:
    """Live encoder combo → (codec, display, encode_speed). Used for non-preview queue jobs."""
    ui = app.ui
    codec_raw = ui.combo_codec.currentText() if hasattr(ui, "combo_codec") else ""
    saved = getattr(app, "_saved_real_encoder", None)
    encoder_display, encoder_codec = _real_encoder_from_combo(ui, saved)
    encoder_codec = resolve_video_encoder(
        codec_raw,
        str(encoder_codec or "libx264"),
        "AV1" in codec_raw and capabilities.av1_encoder_available(),
    )
    encode_speed = "balanced"
    if hasattr(ui, "combo_encode_speed"):
        data = ui.combo_encode_speed.currentData(Qt.UserRole)
        if data:
            encode_speed = normalize_encode_speed(str(data))
    return str(encoder_codec), str(encoder_display or ""), encode_speed


def _mpd_video_codec_info(content: str) -> tuple[str, str]:
    """Return ``(codec_text, source_video_codec)`` from MPD ``codecs`` attrs."""
    for raw in re.findall(r'\bcodecs="([^"]+)"', content or ""):
        token = raw.strip().lower()
        if not token or token.startswith(("mp4a", "opus", "ac-3", "ec-3", "flac", "vorbis", "mp3")):
            continue
        if token.startswith(("hev1", "hvc1", "hevc", "h265")):
            return "H.265 (HEVC)", "hevc"
        if token.startswith(("avc1", "avc3", "h264")):
            return "H.264 (AVC)", "h264"
        if token.startswith(("av01", "av1")):
            return "AV1", "av1"
        if token.startswith(("vp09", "vp9")):
            return "VP9", "vp9"
    return "", ""


def probe_clip_render_defaults(
    clip_path: str,
    app: SteempegApp | None = None,
    *,
    mpds: list[str] | None = None,
    allow_ffprobe: bool = True,
) -> dict:
    """Per-clip Original preset strings from MPD (for queue add without preview).

    Queue-add passes ``allow_ffprobe=False`` so we never spawn ffprobe on the UI
    thread — FPS/bitrate come from MPD text only.
    """
    clip_path = os.path.normpath(clip_path)
    if mpds is None:
        if app is not None:
            mpds = _mpd_paths_for_clip(app, clip_path)
        else:
            mpds = discovery.find_mpd_paths(clip_path)
    if not mpds:
        return {
            "orig_fps": 60,
            "orig_video_mbps": 0.0,
            "orig_audio_kbps": 192,
            "quality_text": "Direct Copy (Lossless)",
            "fps_text": "60 FPS (Original)",
            "bitrate_text": "Unknown Mbps (Original)",
            "codec_text": "",
            "source_video_codec": "",
            "duration_label": "",
        }

    orig_fps = 60
    orig_video_mbps = 0.0
    max_height = 0
    orig_audio_kbps = 192
    codec_text = ""
    source_video_codec = ""
    duration_label = ""

    for mpd_path in mpds:
        try:
            with open(mpd_path, encoding="utf-8") as handle:
                content = handle.read()
            if not duration_label:
                seconds = discovery.parse_duration_seconds(content)
                if seconds is not None and seconds > 0:
                    total = int(seconds)
                    minutes, secs = divmod(total, 60)
                    hours, minutes = divmod(minutes, 60)
                    if hours:
                        duration_label = f"{hours}h {minutes}m"
                    elif minutes:
                        duration_label = f"{minutes}m {secs}s"
                    else:
                        duration_label = f"{secs}s"
            fps_match = re.search(r'\bframeRate="(\d+)(?:/\d+)?"', content)
            if fps_match:
                orig_fps = int(fps_match.group(1))
            elif allow_ffprobe:
                probed = mpd.get_fps(mpd_path)
                if probed:
                    orig_fps = int(probed)
            if allow_ffprobe:
                peak = mpd.get_video_bitrate_mbps(mpd_path)
            else:
                # Bandwidth attrs only — no disk walk / ffprobe on the UI path.
                bws = [
                    int(b)
                    for b in re.findall(
                        r'mimeType="video/[^"]*"[^>]*\bbandwidth="(\d+)"', content
                    )
                ]
                if not bws:
                    bws = [int(b) for b in re.findall(r'\bbandwidth="(\d+)"', content)]
                peak = (max(bws) / 1_000_000.0) if bws else 0.0
            if peak > orig_video_mbps:
                orig_video_mbps = peak
            height_match = re.search(r'\bheight="(\d+)"', content)
            if height_match:
                max_height = max(max_height, int(height_match.group(1)))
            if not codec_text:
                codec_text, source_video_codec = _mpd_video_codec_info(content)
        except OSError:
            pass

    if allow_ffprobe:
        ab = mpd.get_audio_bitrate_kbps(mpds[0])
        if ab:
            orig_audio_kbps = int(ab)
    else:
        try:
            with open(mpds[0], encoding="utf-8") as handle:
                content = handle.read()
            ab_match = re.search(
                r'mimeType="audio/[^"]*"[^>]*\bbandwidth="(\d+)"', content
            )
            if ab_match:
                orig_audio_kbps = max(64, int(int(ab_match.group(1)) / 1000))
        except OSError:
            pass

    quality_text = (
        f"Direct Copy (Lossless, {max_height}p)" if max_height > 0 else "Direct Copy (Lossless)"
    )
    fps_text = f"{orig_fps} FPS (Original)"
    if orig_video_mbps > 0:
        bitrate_text = f"{format_video_mbps(orig_video_mbps)} (Original)"
    else:
        bitrate_text = "Unknown Mbps (Original)"

    return {
        "orig_fps": orig_fps,
        "orig_video_mbps": orig_video_mbps,
        "orig_audio_kbps": orig_audio_kbps,
        "quality_text": quality_text,
        "fps_text": fps_text,
        "bitrate_text": bitrate_text,
        "codec_text": codec_text,
        "source_video_codec": source_video_codec,
        "duration_label": duration_label,
    }


def snapshot_settings_from_ui(
    app: SteempegApp, *, read_hidden_slider: bool = False
) -> RenderJobSettings:
    ui = app.ui
    quality = ui.combo_quality.currentText() if hasattr(ui, "combo_quality") else ""
    fps = ui.combo_fps.currentText() if hasattr(ui, "combo_fps") else ""
    bitrate = ui.combo_bitrate.currentText() if hasattr(ui, "combo_bitrate") else ""
    codec_raw = ui.combo_codec.currentText() if hasattr(ui, "combo_codec") else ""
    container_format = (
        ui.combo_container.currentText() if hasattr(ui, "combo_container") else "MP4"
    )
    saved = getattr(app, "_saved_real_encoder", None)
    encoder_display, encoder_codec = _real_encoder_from_combo(ui, saved)
    encoder_codec = resolve_video_encoder(
        codec_raw,
        str(encoder_codec),
        "AV1" in codec_raw and capabilities.av1_encoder_available(),
        container=container_format,
    )
    output_preset = (
        ui.combo_output_preset.currentText() if hasattr(ui, "combo_output_preset") else "Custom"
    )

    audio_only = ui.check_audio_only.isChecked() if hasattr(ui, "check_audio_only") else False
    mute_audio = ui.check_mute_audio.isChecked() if hasattr(ui, "check_mute_audio") else False
    audio_format = ui.combo_audio_format.currentText() if hasattr(ui, "combo_audio_format") else "AAC"
    audio_bitrate = (
        ui.combo_audio_bitrate.currentText() if hasattr(ui, "combo_audio_bitrate") else "192 kbps"
    )

    save_dir = resolve_app_export_folder(app, notify=False)
    output_basename = ui.input_filename.text().strip() if hasattr(ui, "input_filename") else "rendered"

    trim_start_ms = 0
    trim_end_ms = 0
    is_trim_mode = False
    trim_ranges: list[dict[str, Any]] = []
    trim_sequence: list[str] = []
    trim_export_mode = "joined"
    preview = getattr(app, "_preview_clip_path", None)
    if (
        preview
        and hasattr(app, "custom_timeline")
        and app.custom_timeline.is_trim_mode
    ):
        from steempeg.core.trim_model import trim_fields_from_snapshot

        snap = app.custom_timeline.trim_model.snapshot
        tfields = trim_fields_from_snapshot(snap)
        is_trim_mode = bool(tfields["is_trim_mode"])
        trim_start_ms = int(tfields["trim_start_ms"])
        trim_end_ms = int(tfields["trim_end_ms"])
        trim_ranges = [dict(r) for r in tfields["trim_ranges"]]
        trim_sequence = list(tfields["trim_sequence"])
        trim_export_mode = str(tfields["trim_export_mode"])

    size_slider_index = 0
    if hasattr(ui, "size_slider") and (
        ui.size_slider.isVisible() or (read_hidden_slider and "Target File Size" in quality)
    ):
        size_slider_index = ui.size_slider.value()

    custom_fps = None
    if "Custom" in fps and hasattr(app, "input_custom_fps"):
        try:
            custom_fps = int(app.input_custom_fps.text().strip())
        except ValueError:
            pass

    custom_vbitrate = None
    if "Custom" in bitrate and hasattr(app, "input_custom_vbitrate"):
        try:
            custom_vbitrate = float(app.input_custom_vbitrate.text().replace(",", ".").strip())
        except ValueError:
            pass

    custom_abitrate = None
    if "Custom" in audio_bitrate and hasattr(app, "input_custom_abitrate"):
        try:
            custom_abitrate = int(app.input_custom_abitrate.text().strip())
        except ValueError:
            pass

    encode_speed = "balanced"
    if hasattr(ui, "combo_encode_speed"):
        data = ui.combo_encode_speed.currentData(Qt.UserRole)
        if data:
            encode_speed = normalize_encode_speed(str(data))

    encoder_device_id = ""
    encoder_device_name = ""
    if hasattr(app, "_selected_encoder_device"):
        try:
            dev = app._selected_encoder_device(str(encoder_codec), encoder_display)
            if dev is not None and not dev.locked:
                encoder_device_id = str(dev.device_id or "")
                encoder_device_name = str(dev.name or "")
        except Exception:
            pass

    return RenderJobSettings(
        quality_text=quality,
        fps_text=fps,
        bitrate_text=bitrate,
        codec_text=codec_raw,
        encoder_codec=str(encoder_codec),
        encoder_display=encoder_display,
        encoder_device_id=encoder_device_id,
        encoder_device_name=encoder_device_name,
        audio_only=audio_only,
        mute_audio=mute_audio,
        smart_renderer=(not hasattr(ui, "check_smart_renderer") or ui.check_smart_renderer.isChecked()),
        audio_format=audio_format,
        audio_bitrate_text=audio_bitrate,
        output_basename=output_basename,
        save_dir=save_dir,
        trim_start_ms=trim_start_ms,
        trim_end_ms=trim_end_ms,
        is_trim_mode=is_trim_mode,
        trim_ranges=trim_ranges,
        trim_sequence=trim_sequence,
        trim_export_mode=trim_export_mode,
        custom_target_bitrate=int(getattr(app, "custom_target_bitrate", 1500)),
        custom_target_height=int(getattr(app, "custom_target_height", -1)),
        custom_target_mb=int(getattr(app, "custom_target_mb", 0) or 0),
        custom_target_lossless=bool(getattr(app, "custom_target_lossless", False)),
        size_slider_index=size_slider_index,
        custom_fps=custom_fps,
        custom_vbitrate=custom_vbitrate,
        custom_abitrate=custom_abitrate,
        orig_fps=int(getattr(app, "current_orig_fps", 60)),
        orig_video_mbps=float(getattr(app, "current_orig_bitrate", 0.0)),
        orig_audio_kbps=int(getattr(app, "current_orig_audio_bitrate", 192)),
        container_format=container_format or "MP4",
        output_preset=output_preset or "Custom",
        encode_speed=encode_speed,
        **snapshot_pro_fields(app),
    )


def _output_basename_for_clip(app: SteempegApp, clip_path: str, settings: RenderJobSettings) -> str:
    if os.path.isfile(clip_path):
        stem = os.path.splitext(os.path.basename(clip_path))[0]
        default_name = f"{stem}_rendered"
        preview = getattr(app, "_rendered_media_path", None) or getattr(
            app, "_preview_clip_path", None
        )
        if (
            preview
            and os.path.normcase(os.path.abspath(preview))
            == os.path.normcase(os.path.abspath(clip_path))
        ):
            return settings.output_basename or default_name
        return default_name

    clip_folder = os.path.basename(clip_path)
    default_name = f"{clip_folder}_rendered"

    if not hasattr(app.ui, "table_clips") or app.ui.table_clips.currentRow() < 0:
        return default_name

    row = app.ui.table_clips.currentRow()
    current_path = app.ui.table_clips.item(row, 0).data(Qt.UserRole)
    if current_path and os.path.normpath(current_path) == os.path.normpath(clip_path):
        return settings.output_basename or default_name
    return default_name


@dataclass
class QueueAddPayload:
    """UI-thread snapshot so MPD walk / probe can run off the GUI thread."""

    clip_path: str
    same_preview: bool
    settings: Optional[RenderJobSettings]
    encoder_codec: str
    encoder_display: str
    encode_speed: str
    meta: dict[str, Any]
    cache_dir: str
    current_game_icon: str
    is_cured: bool
    salvage_mpds: list[str]
    trim: dict[str, Any]
    clip_memory: dict[str, Any]
    existing_export: Optional[dict[str, Any]]
    output_basename: str
    save_dir: str


def _format_duration_label_sec(seconds: float) -> str:
    if seconds is None or seconds <= 0:
        return ""
    total = int(seconds)
    minutes, secs = divmod(total, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h {minutes}m"
    if minutes:
        return f"{minutes}m {secs}s"
    return f"{secs}s"


def _file_render_meta(app: SteempegApp, file_path: str) -> dict[str, str]:
    stem = os.path.splitext(os.path.basename(file_path))[0]
    game_name = stem
    icon_path = ""
    if hasattr(app, "_resolved_rendered_meta"):
        try:
            title, resolved_icon, _thumb, _unknown, _game = app._resolved_rendered_meta(
                file_path, os.path.basename(file_path)
            )
            game_name = str(title or stem)
            icon_path = str(resolved_icon or "")
        except Exception:
            pass
    clip_date = ""
    clip_time = ""
    try:
        from datetime import datetime
        from steempeg.infra.locale_time import format_clip_date, format_clip_time

        dt = datetime.fromtimestamp(os.path.getmtime(file_path))
        clip_date = format_clip_date(dt)
        clip_time = format_clip_time(dt)
    except OSError:
        pass
    return {
        "game_name": game_name,
        "game_icon_path": icon_path,
        "clip_date": clip_date,
        "clip_time": clip_time,
        "duration_label": "",
    }


def _seed_file_job_settings(
    file_path: str,
    defaults: dict[str, Any],
    *,
    save_dir: str,
    encoder_codec: str,
    encoder_display: str,
    encode_speed: str,
    output_basename: str = "",
) -> RenderJobSettings:
    from steempeg.render.quality_presets import original_quality_label

    has_video = bool(defaults.get("has_video"))
    source_height = int(defaults.get("height") or 0)
    source_fps = int(defaults.get("fps") or (60 if has_video else 0))
    source_bitrate = float(defaults.get("bitrate_mbps") or 0.0)
    video_codec_raw = str(defaults.get("video_codec_raw") or "")
    audio_codec_raw = str(defaults.get("audio_codec_raw") or "")
    ext = os.path.splitext(file_path)[1].lower()
    stem = os.path.splitext(os.path.basename(file_path))[0]

    if has_video:
        container = preferred_stream_copy_container(
            ext, video_codec_raw, audio_codec_raw, mute_audio=False
        )
        return RenderJobSettings(
            quality_text=original_quality_label(source_height or None),
            fps_text=f"{source_fps} FPS (Original)",
            bitrate_text=(
                f"{format_video_mbps(source_bitrate)} (Original)"
                if source_bitrate > 0
                else "Unknown Mbps (Original)"
            ),
            codec_text=str(defaults.get("codec_text") or "H.264 (AVC)"),
            encoder_codec=encoder_codec,
            encoder_display=encoder_display,
            encode_speed=encode_speed,
            audio_only=False,
            mute_audio=False,
            audio_format="Copy",
            audio_bitrate_text=f"{int(defaults.get('audio_bitrate_kbps') or 192)} kbps",
            container_format=container,
            orig_fps=source_fps,
            orig_video_mbps=source_bitrate,
            orig_audio_kbps=int(defaults.get("audio_bitrate_kbps") or 192),
            save_dir=save_dir,
            output_basename=output_basename or f"{stem}_rendered",
            source_video_codec=video_codec_raw,
            source_audio_codec=audio_codec_raw,
        )

    return RenderJobSettings(
        quality_text="Direct Copy (Lossless)",
        fps_text="",
        bitrate_text="",
        codec_text="",
        encoder_codec=encoder_codec,
        encoder_display=encoder_display,
        encode_speed=encode_speed,
        audio_only=True,
        mute_audio=False,
        audio_format="Copy",
        audio_bitrate_text=f"{int(defaults.get('audio_bitrate_kbps') or 192)} kbps",
        container_format="MP4",
        orig_fps=0,
        orig_video_mbps=0.0,
        orig_audio_kbps=int(defaults.get("audio_bitrate_kbps") or 192),
        save_dir=save_dir,
        output_basename=output_basename or f"{stem}_rendered",
        source_video_codec="",
        source_audio_codec=audio_codec_raw,
    )


def collect_queue_add_payload(
    app: SteempegApp, clip_path: str
) -> Optional[QueueAddPayload]:
    """Read widgets / tables only. Safe to call from the UI thread."""
    clip_path = os.path.normpath(clip_path)
    is_file = os.path.isfile(clip_path)
    if not is_file and not os.path.isdir(clip_path):
        logging.warning("build_render_job_from_ui: not a clip folder or media file: %s", clip_path)
        return None

    is_cured = False
    if not is_file and hasattr(app, "_is_clip_cured"):
        try:
            is_cured = bool(app._is_clip_cured(clip_path))
        except Exception:
            is_cured = False

    salvage_mpds = (
        [] if is_file else list(getattr(app, "_salvaged_clips", {}).get(clip_path, []) or [])
    )
    meta = (
        _file_render_meta(app, clip_path)
        if is_file
        else (find_clip_metadata(app, clip_path) or {})
    )
    if is_file:
        preview = getattr(app, "_rendered_media_path", None) or getattr(
            app, "_preview_clip_path", None
        )
        same_preview = bool(
            preview
            and os.path.normcase(os.path.abspath(preview))
            == os.path.normcase(os.path.abspath(clip_path))
        )
    else:
        preview = getattr(app, "_preview_clip_path", None)
        same_preview = bool(preview and os.path.normpath(preview) == clip_path)
    enc_codec, enc_display, enc_speed = _ui_encoder_snapshot(app)

    already_queued = False
    if hasattr(app, "render_queue"):
        try:
            already_queued = bool(app.render_queue.contains_clip(clip_path))
        except Exception:
            already_queued = False
    # Live RS only for the open clip's first enqueue. Other clips and
    # duplicates start at Original — one preset for everyone is Presets in RS.
    settings = (
        snapshot_settings_from_ui(app, read_hidden_slider=True)
        if same_preview and not already_queued
        else None
    )
    save_dir = ""
    if settings is not None:
        save_dir = str(settings.save_dir or "")
    if not save_dir:
        save_dir = resolve_app_export_folder(app, notify=False)

    trim = {
        "is_trim_mode": False,
        "trim_start_ms": 0,
        "trim_end_ms": 0,
        "trim_ranges": [],
        "trim_sequence": [],
        "trim_export_mode": "joined",
    }
    if not same_preview and hasattr(app, "_trim_state_for_clip"):
        try:
            trim = dict(app._trim_state_for_clip(clip_path) or {})
        except Exception:
            pass

    clip_memory = dict(
        getattr(app, "_clip_session_memory", {}).get(clip_path, {}) or {}
    )
    existing_export = None
    if not same_preview and not clip_memory and hasattr(app, "render_queue"):
        existing = app.render_queue.find_by_clip_path(clip_path)
        if existing is not None:
            s = existing.settings
            existing_export = {
                "container_format": s.container_format or "MP4",
                "codec_text": s.codec_text,
                "audio_format": s.audio_format,
                "output_preset": s.output_preset or "Custom",
                "audio_only": bool(s.audio_only),
                "mute_audio": bool(s.mute_audio),
                "smart_renderer": s.smart_renderer,
            }

    basename_src = settings or RenderJobSettings(
        output_basename=(
            app.ui.input_filename.text().strip()
            if hasattr(app.ui, "input_filename")
            else "rendered"
        )
    )
    output_basename = _output_basename_for_clip(app, clip_path, basename_src)

    return QueueAddPayload(
        clip_path=clip_path,
        same_preview=same_preview,
        settings=settings,
        encoder_codec=enc_codec,
        encoder_display=enc_display,
        encode_speed=enc_speed,
        meta=dict(meta),
        cache_dir=str(getattr(app, "cache_dir", "") or ""),
        current_game_icon=str(
            meta.get("game_icon_path") if is_file else (getattr(app, "current_game_icon", "") or "")
        ),
        is_cured=is_cured,
        salvage_mpds=salvage_mpds,
        trim=trim,
        clip_memory=clip_memory,
        existing_export=existing_export,
        output_basename=output_basename,
        save_dir=save_dir,
    )


def _apply_export_memory_to_settings(
    settings: RenderJobSettings,
    *,
    clip_memory: dict[str, Any],
    existing_export: Optional[dict[str, Any]],
) -> None:
    if clip_memory:
        saved_quality = clip_memory.get("source_quality")
        if is_original_reencode_text(saved_quality):
            settings.quality_text = saved_quality
            settings.bitrate_text = "Source Max"
        settings.container_format = clip_memory.get("container", "MP4")
        saved_codec = clip_memory.get("codec_text")
        if saved_codec:
            settings.codec_text = saved_codec
        elif not settings.codec_text:
            settings.codec_text = "H.265 (HEVC)"
        settings.audio_format = clip_memory.get("audio_format", "AAC")
        settings.output_preset = clip_memory.get("output_preset", "Custom")
        settings.audio_only = bool(clip_memory.get("audio_only", False))
        settings.mute_audio = bool(clip_memory.get("mute_audio", False))
        settings.smart_renderer = bool(clip_memory.get("smart_renderer", True))
        return
    if not existing_export:
        return
    settings.container_format = existing_export.get("container_format") or "MP4"
    settings.codec_text = existing_export.get("codec_text") or settings.codec_text
    settings.audio_format = existing_export.get("audio_format") or settings.audio_format
    settings.output_preset = existing_export.get("output_preset") or "Custom"
    settings.audio_only = bool(existing_export.get("audio_only", False))
    settings.mute_audio = bool(existing_export.get("mute_audio", False))
    settings.smart_renderer = bool(existing_export.get("smart_renderer", True))


def _duration_label_from_mpd(mpd_path: str) -> str:
    try:
        with open(mpd_path, encoding="utf-8") as handle:
            content = handle.read()
        seconds = discovery.parse_duration_seconds(content)
        if seconds is None or seconds <= 0:
            return ""
        total = int(seconds)
        minutes, secs = divmod(total, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}h {minutes}m"
        if minutes:
            return f"{minutes}m {secs}s"
        return f"{secs}s"
    except OSError:
        return ""


def _build_file_render_job_from_payload(payload: QueueAddPayload) -> Optional[RenderJob]:
    file_path = os.path.abspath(os.path.normpath(payload.clip_path))
    defaults = probe_media_file_render_defaults(file_path)
    if not defaults:
        logging.warning("build_render_job_from_payload: unreadable media file %s", file_path)
        return None
    meta = payload.meta or {}
    stem = os.path.splitext(os.path.basename(file_path))[0]
    has_video = bool(defaults.get("has_video"))
    if payload.same_preview and payload.settings is not None:
        settings = payload.settings
        settings.orig_fps = int(defaults.get("fps") or settings.orig_fps or 0)
        settings.orig_video_mbps = float(
            defaults.get("bitrate_mbps") or settings.orig_video_mbps or 0.0
        )
        settings.orig_audio_kbps = int(
            defaults.get("audio_bitrate_kbps") or settings.orig_audio_kbps or 192
        )
        settings.source_video_codec = str(defaults.get("video_codec_raw") or "")
        settings.source_audio_codec = str(defaults.get("audio_codec_raw") or "")
        if not settings.save_dir:
            settings.save_dir = payload.save_dir
        if not has_video:
            settings.audio_only = True
            settings.mute_audio = False
        if not settings.output_basename:
            settings.output_basename = payload.output_basename or f"{stem}_rendered"
    else:
        settings = _seed_file_job_settings(
            file_path,
            defaults,
            save_dir=payload.save_dir,
            encoder_codec=payload.encoder_codec,
            encoder_display=payload.encoder_display,
            encode_speed=payload.encode_speed,
            output_basename=payload.output_basename or f"{stem}_rendered",
        )
        settings.is_trim_mode = bool(payload.trim.get("is_trim_mode", False))
        settings.trim_start_ms = int(payload.trim.get("trim_start_ms", 0))
        settings.trim_end_ms = int(payload.trim.get("trim_end_ms", 0))
        settings.trim_ranges = [
            dict(r) for r in (payload.trim.get("trim_ranges") or []) if isinstance(r, dict)
        ]
        settings.trim_sequence = list(payload.trim.get("trim_sequence") or [])
        settings.trim_export_mode = (
            "separate"
            if str(payload.trim.get("trim_export_mode") or "").strip().lower() == "separate"
            else "joined"
        )

    if payload.same_preview and payload.settings is not None and not payload.settings.is_trim_mode:
        settings.is_trim_mode = False
        settings.trim_start_ms = 0
        settings.trim_end_ms = 0
        settings.trim_ranges = []
        settings.trim_sequence = []
        settings.trim_export_mode = "joined"

    duration_label = str(meta.get("duration_label") or "") or _format_duration_label_sec(
        float(defaults.get("duration") or 0.0)
    )
    job = RenderJob(
        clip_path=file_path,
        game_name=str(meta.get("game_name") or stem),
        clip_date=str(meta.get("clip_date") or ""),
        clip_time=str(meta.get("clip_time") or ""),
        game_icon_path=str(meta.get("game_icon_path") or payload.current_game_icon or ""),
        settings=settings,
        duration_label=duration_label,
    )
    job.refresh_output_path()
    return job


def build_render_job_from_payload(payload: QueueAddPayload) -> Optional[RenderJob]:
    """MPD walk / probe / job assemble — no Qt widgets (worker-safe)."""
    clip_path = payload.clip_path
    if os.path.isfile(clip_path):
        return _build_file_render_job_from_payload(payload)
    real_mpds = discovery.find_mpd_paths(clip_path)
    salvage_mpds = list(payload.salvage_mpds)
    if payload.is_cured and not salvage_mpds:
        salvage_mpds = _salvage_mpd_paths(clip_path)
    # A cured clip's own session.mpd is the broken one; render from the salvage
    # manifest just like the main render path (_mpd_paths_for_clip) does.
    if salvage_mpds and (payload.is_cured or not real_mpds):
        mpds = salvage_mpds
    else:
        mpds = real_mpds
        salvage_mpds = []
    if not mpds:
        logging.warning("build_render_job_from_ui: no MPD for %s", clip_path)
        return None

    meta = payload.meta or {}
    duration_label = str(meta.get("duration_label") or "")
    if payload.same_preview and payload.settings is not None:
        settings = payload.settings
    else:
        defaults = probe_clip_render_defaults(
            clip_path, app=None, mpds=mpds, allow_ffprobe=False
        )
        settings = RenderJobSettings(
            quality_text=defaults["quality_text"],
            fps_text=defaults["fps_text"],
            bitrate_text=defaults["bitrate_text"],
            codec_text=str(defaults.get("codec_text") or ""),
            orig_fps=int(defaults["orig_fps"]),
            orig_video_mbps=float(defaults["orig_video_mbps"]),
            orig_audio_kbps=int(defaults["orig_audio_kbps"]),
            save_dir=payload.save_dir,
            encoder_codec=payload.encoder_codec,
            encoder_display=payload.encoder_display,
            encode_speed=payload.encode_speed,
            source_video_codec=str(defaults.get("source_video_codec") or ""),
        )
        _apply_export_memory_to_settings(
            settings,
            clip_memory=payload.clip_memory,
            existing_export=payload.existing_export,
        )
        settings.encoder_codec = payload.encoder_codec
        settings.encoder_display = payload.encoder_display
        settings.encode_speed = payload.encode_speed
        duration_label = str(defaults.get("duration_label") or "") or duration_label
        settings.is_trim_mode = bool(payload.trim.get("is_trim_mode", False))
        settings.trim_start_ms = int(payload.trim.get("trim_start_ms", 0))
        settings.trim_end_ms = int(payload.trim.get("trim_end_ms", 0))
        settings.trim_ranges = [
            dict(r) for r in (payload.trim.get("trim_ranges") or []) if isinstance(r, dict)
        ]
        settings.trim_sequence = list(payload.trim.get("trim_sequence") or [])
        settings.trim_export_mode = (
            "separate"
            if str(payload.trim.get("trim_export_mode") or "").strip().lower() == "separate"
            else "joined"
        )

    settings.output_basename = payload.output_basename or settings.output_basename

    if payload.same_preview and payload.settings is not None:
        if not payload.settings.is_trim_mode:
            settings.is_trim_mode = False
            settings.trim_start_ms = 0
            settings.trim_end_ms = 0
            settings.trim_ranges = []
            settings.trim_sequence = []
            settings.trim_export_mode = "joined"

    icon_path = game_icon_path_for_clip(payload.cache_dir, clip_path)
    if not icon_path or not os.path.exists(icon_path):
        icon_path = payload.current_game_icon or icon_path

    if not duration_label and mpds:
        duration_label = _duration_label_from_mpd(mpds[0])

    job = RenderJob(
        clip_path=clip_path,
        game_name=meta.get("game_name") or os.path.basename(clip_path),
        clip_date=meta.get("clip_date", ""),
        clip_time=meta.get("clip_time", ""),
        game_icon_path=icon_path,
        settings=settings,
        salvage_mpds=salvage_mpds,
        duration_label=duration_label,
    )
    job.refresh_output_path()
    return job


def build_render_job_from_ui(app: SteempegApp, clip_path: str) -> Optional[RenderJob]:
    """Snapshot the current settings panel into a queue job for ``clip_path``."""
    if os.path.isfile(clip_path):
        return build_render_job_from_file(app, clip_path)
    payload = collect_queue_add_payload(app, clip_path)
    if payload is None:
        return None
    return build_render_job_from_payload(payload)


def probe_media_file_render_defaults(file_path: str) -> dict[str, Any] | None:
    """Read the source properties needed to seed Render Settings for a flat media file."""
    from steempeg.core.rendered_media import resolve_ffprobe_exe
    from steempeg.render.multi_trim import probe_media_streams

    try:
        info = probe_media_streams(resolve_ffprobe_exe(), file_path)
    except (OSError, RuntimeError, TypeError, ValueError):
        return None
    video = info.get("video") or {}
    audio = info.get("audio") or {}
    if not video and not audio:
        return None

    def _rate(value: Any) -> int:
        try:
            parsed = Fraction(str(value or "0"))
            return max(1, round(float(parsed)))
        except (TypeError, ValueError, ZeroDivisionError):
            return 60

    def _number(value: Any) -> float:
        try:
            return float(value)
        except (TypeError, ValueError):
            return 0.0

    has_video = bool(video)
    has_audio = bool(audio)
    video_codec_raw = str(video.get("codec_name") or "").lower()
    audio_codec_raw = str(audio.get("codec_name") or "").lower()
    codec_text = (
        "H.265 (HEVC)" if video_codec_raw in {"hevc", "h265"}
        else "H.264 (AVC)" if video_codec_raw in {"h264", "avc"}
        else "AV1" if video_codec_raw == "av1"
        else "VP9" if video_codec_raw == "vp9"
        else "H.264 (AVC)"
    )
    width = int(video.get("width") or 0) if has_video else 0
    height = int(video.get("height") or 0) if has_video else 0
    fps = _rate(video.get("avg_frame_rate") or video.get("r_frame_rate")) if has_video else 0
    fmt = info.get("format") or {}
    bitrate = (_number(video.get("bit_rate")) / 1_000_000.0) if has_video else 0.0
    if has_video and bitrate <= 0:
        bitrate = _number(fmt.get("bit_rate")) / 1_000_000.0
    raw_audio_rate = _number(audio.get("bit_rate")) if has_audio else 0.0
    if not has_video and raw_audio_rate <= 0:
        raw_audio_rate = _number(fmt.get("bit_rate"))
    audio_bitrate = int(raw_audio_rate / 1000.0) if raw_audio_rate > 0 else 192
    duration = (
        _number(video.get("duration"))
        or _number(audio.get("duration"))
        or _number(fmt.get("duration"))
    )
    try:
        file_size_bytes = int(os.path.getsize(file_path))
    except OSError:
        file_size_bytes = 0
    return {
        "has_video": has_video,
        "has_audio": has_audio,
        "width": width,
        "height": height,
        "video_codec_raw": video_codec_raw,
        "audio_codec_raw": audio_codec_raw,
        "codec_text": codec_text,
        "fps": fps,
        "bitrate_mbps": bitrate,
        "audio_bitrate_kbps": max(1, audio_bitrate),
        "duration": max(0.0, duration),
        "file_size_bytes": max(0, file_size_bytes),
    }


def build_render_job_from_file(
    app: SteempegApp,
    file_path: str,
    *,
    use_live_ui: bool | None = None,
) -> Optional[RenderJob]:
    """Build a queue job that re-encodes or stream-copies a finished media file."""
    file_path = os.path.abspath(os.path.normpath(file_path))
    if not os.path.isfile(file_path):
        return None
    defaults = probe_media_file_render_defaults(file_path)
    if not defaults:
        return None

    preview = getattr(app, "_rendered_media_path", None) or getattr(
        app, "_preview_clip_path", None
    )
    same_preview = bool(
        preview
        and os.path.normcase(os.path.abspath(preview)) == os.path.normcase(file_path)
    )
    use_ui = same_preview if use_live_ui is None else bool(use_live_ui)
    stem = os.path.splitext(os.path.basename(file_path))[0]
    save_dir = resolve_app_export_folder(app, notify=False)
    has_video = bool(defaults.get("has_video"))

    if use_ui:
        settings = snapshot_settings_from_ui(app, read_hidden_slider=True)
        settings.orig_fps = int(defaults.get("fps") or settings.orig_fps or 0)
        settings.orig_video_mbps = float(
            defaults.get("bitrate_mbps") or settings.orig_video_mbps or 0.0
        )
        settings.orig_audio_kbps = int(
            defaults.get("audio_bitrate_kbps") or settings.orig_audio_kbps or 192
        )
        settings.source_video_codec = str(defaults.get("video_codec_raw") or "")
        settings.source_audio_codec = str(defaults.get("audio_codec_raw") or "")
        if not settings.save_dir:
            settings.save_dir = save_dir
        if not has_video:
            settings.audio_only = True
            settings.mute_audio = False
        if not settings.output_basename:
            settings.output_basename = f"{stem}_rendered"
    else:
        enc_codec, enc_display, enc_speed = _ui_encoder_snapshot(app)
        settings = _seed_file_job_settings(
            file_path,
            defaults,
            save_dir=save_dir,
            encoder_codec=enc_codec,
            encoder_display=enc_display,
            encode_speed=enc_speed,
            output_basename=f"{stem}_rendered",
        )

    meta = _file_render_meta(app, file_path)
    duration_label = _format_duration_label_sec(float(defaults.get("duration") or 0.0))
    job = RenderJob(
        clip_path=file_path,
        game_name=meta["game_name"],
        clip_date=meta["clip_date"],
        clip_time=meta["clip_time"],
        game_icon_path=meta["game_icon_path"],
        settings=settings,
        duration_label=duration_label,
    )
    job.refresh_output_path()
    return job


def resolve_render_params(job: RenderJob, ffmpeg_exe: str) -> Optional[ResolvedRenderParams]:
    """Turn a job's stored settings into RenderThread arguments."""
    s = job.settings
    # Jobs only keep salvage manifests for cured or manifest-less clips.
    salvage_mpds = [p for p in (getattr(job, "salvage_mpds", []) or []) if os.path.isfile(p)]
    if os.path.isfile(job.clip_path):
        all_mpds = [job.clip_path]
    else:
        all_mpds = salvage_mpds or discovery.find_mpd_paths(job.clip_path)
    if not all_mpds:
        return None

    output_file = job.output_file or job.refresh_output_path()
    if os.path.isfile(job.clip_path):
        try:
            same = (
                os.path.normcase(os.path.abspath(output_file))
                == os.path.normcase(os.path.abspath(job.clip_path))
            )
        except OSError:
            same = False
        if same:
            output_file = job.refresh_output_path()

    quality_text = s.quality_text
    fps_text = s.fps_text
    bitrate_text = s.bitrate_text
    # Original needs only the requested encoder family for possible local
    # repairs. Don't run hardware test encodes on the UI thread for a copy.
    if is_original_video_export(quality_text, fps_text, s.audio_only):
        selected_encoder = s.encoder_codec or "libx264"
    else:
        selected_encoder = resolve_video_encoder(
            s.codec_text,
            s.encoder_codec,
            "AV1" in s.codec_text and capabilities.av1_encoder_available(),
            container=s.container_format,
        )

    from steempeg.core.trim_model import snapshot_from_settings

    trim_snap = snapshot_from_settings(s)
    trim_start_sec = -1.0
    trim_duration_sec = -1.0
    trim_ranges_sec: list[tuple[float, float]] = []
    trim_export_mode = "joined"
    if trim_snap.is_trim_mode:
        trim_ranges_sec = trim_snap.range_tuples_sec()
        trim_export_mode = trim_snap.export_mode
        if len(trim_ranges_sec) == 1:
            start_s, end_s = trim_ranges_sec[0]
            if end_s > start_s:
                trim_start_sec = start_s
                trim_duration_sec = end_s - start_s
        else:
            start_ms, end_ms = trim_snap.legacy_bounds_ms
            if end_ms > start_ms:
                trim_start_sec = start_ms / 1000.0
                trim_duration_sec = (end_ms - start_ms) / 1000.0

    orig_fps = s.orig_fps or 60
    max_allowed_fps = min(60, orig_fps)
    fps_multiplier = 1.0
    out_fps = float(orig_fps)

    if "Custom" in fps_text:
        try:
            val = s.custom_fps if s.custom_fps is not None else max_allowed_fps
            val = max(1, min(val, max_allowed_fps))
            fps_text = f"{val} FPS"
            fps_multiplier = val / orig_fps if orig_fps > 0 else 1.0
            out_fps = float(val)
        except (TypeError, ValueError):
            fps_text = f"{max_allowed_fps} FPS"
            out_fps = float(max_allowed_fps)
    else:
        try:
            selected_fps = int(re.search(r"(\d+)", fps_text).group(1))
            fps_multiplier = selected_fps / orig_fps if orig_fps > 0 else 1.0
            if "Original" not in fps_text:
                out_fps = float(selected_fps)
        except (AttributeError, ValueError):
            pass

    video_bitrate = "12M"
    orig_v_bitrate = s.orig_video_mbps or 10.0
    target_scale_h = -1
    reencode = is_original_reencode_text(quality_text)
    if reencode:
        video_bitrate = f"{max(int(orig_v_bitrate * fps_multiplier * 1000), 100)}k"

    if "Target File Size" in quality_text:
        from steempeg.render.target_size import retarget_job_file_size

        retarget_job_file_size(job)
        video_bitrate = f"{s.custom_target_bitrate}k"
        target_scale_h = s.custom_target_height
    elif "Custom" in bitrate_text:
        try:
            val = s.custom_vbitrate if s.custom_vbitrate is not None else orig_v_bitrate
            val = max(0.1, min(float(val), orig_v_bitrate))
            final_bitrate = int(val * fps_multiplier * 1000)
            final_bitrate = max(final_bitrate, 100)
            video_bitrate = f"{final_bitrate}k"
        except (TypeError, ValueError):
            final_bitrate = max(int(orig_v_bitrate * fps_multiplier * 1000), 100)
            video_bitrate = f"{final_bitrate}k"
    elif "Original" not in bitrate_text:
        match = re.search(r"-\s*([\d.]+)\s*Mbps", bitrate_text)
        if match:
            mbps = float(match.group(1))
            if not reencode or mbps > 0:
                final_bitrate = max(int(mbps * 1000), 100)
                video_bitrate = f"{final_bitrate}k"

    if is_direct_copy_text(quality_text) and "Target File Size" not in quality_text:
        # Unused while Original stream-copies. A trim re-encodes this window
        # at the source rate, because copy cannot start mid-chunk.
        video_bitrate = f"{max(int(round(float(orig_v_bitrate) * 1000)), 100)}k"

    orig_a_bitrate = s.orig_audio_kbps or 192
    audio_bitrate_kbps = "192k"
    if "Custom" in s.audio_bitrate_text:
        try:
            val = s.custom_abitrate if s.custom_abitrate is not None else orig_a_bitrate
            val = max(1, min(int(val), orig_a_bitrate))
            audio_bitrate_kbps = f"{val}k"
        except (TypeError, ValueError):
            audio_bitrate_kbps = f"{orig_a_bitrate}k"
    elif s.audio_bitrate_text:
        audio_bitrate_kbps = s.audio_bitrate_text.split(" ")[0] + "k"

    return ResolvedRenderParams(
        all_mpds=all_mpds,
        quality_text=quality_text,
        output_file=output_file,
        ffmpeg_exe=ffmpeg_exe,
        save_dir=s.save_dir,
        selected_encoder=selected_encoder,
        video_bitrate=video_bitrate,
        fps_text=fps_text,
        audio_only=s.audio_only,
        mute_audio=s.mute_audio,
        smart_renderer=s.smart_renderer,
        audio_format=s.audio_format,
        audio_bitrate_kbps=audio_bitrate_kbps,
        target_scale_h=target_scale_h,
        trim_start_sec=trim_start_sec,
        trim_duration_sec=trim_duration_sec,
        trim_ranges=trim_ranges_sec,
        trim_export_mode=trim_export_mode,
        container_format=s.container_format or "MP4",
        encode_speed=normalize_encode_speed(s.encode_speed),
        rate_control=normalize_rate_control(s.pro_rate_control),
        quality_value=int(s.pro_quality if s.pro_quality is not None else -1),
        two_pass=bool(s.pro_two_pass),
        ten_bit=bool(s.pro_ten_bit),
        preset=str(s.pro_preset or ""),
        tune=str(s.pro_tune or ""),
        keyint_frames=keyint_frames(s.pro_keyint_sec, out_fps),
        deep_verify=bool(s.pro_deep_verify),
        encoder_device_id=str(getattr(s, "encoder_device_id", "") or ""),
    )
