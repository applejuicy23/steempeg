"""Audio/video format combos, GPU/encoder selection, and output preset controls."""
from __future__ import annotations

import logging
import os
from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QFileDialog
from steempeg.core import capabilities
from steempeg.render.quality_presets import is_direct_copy_text
from steempeg.core.dash import discovery, mpd, repair
from steempeg.ui.icon_assets import encoder_combo_icon
from steempeg.render.output_formats import (
    AUDIO_FORMATS,
    CONTAINERS,
    OUTPUT_PRESETS,
    VIDEO_CODEC_ITEMS,
    audio_needs_bitrate,
    is_valid_output_combo,
    normalize_container,
    resolve_video_encoder,
)
from steempeg.render.encode_speed import (
    ENCODE_SPEED_OPTIONS,
    encode_speed_hint,
    encoder_family,
    normalize_encode_speed,
)
from steempeg.render.queue_display import encoder_vendor_logo_key
from steempeg.ui.widgets.combo_chrome import find_enabled_combo_text, set_combo_item_enabled
from steempeg.ui.render_job_builder import (
    DIRECT_COPY_ENCODER_DATA,
    DIRECT_COPY_ENCODER_LABEL,
    _real_encoder_from_combo,
)


class RenderFormatControlsMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def _detect_clip_has_audio(self, all_mpds) -> bool:
        """True if any source manifest/folder carries a real audio stream."""
        for mpd_path in all_mpds:
            try:
                with open(mpd_path, "r", encoding="utf-8") as f:
                    content = f.read()
                    if 'contentType="audio"' in content or 'mimeType="audio' in content:
                        return True
            except OSError:
                pass
            folder = os.path.dirname(mpd_path)
            init_a = os.path.join(folder, "init-stream1.m4s")
            if os.path.isfile(init_a) and os.path.getsize(init_a) > 100:
                # Stop at the first audio chunk — full listdir on long clips is laggy.
                try:
                    with os.scandir(folder) as entries:
                        for entry in entries:
                            name = entry.name
                            if name.startswith("chunk-stream1-") and name.endswith(".m4s"):
                                return True
                except OSError:
                    pass
            try:
                kbps = self.get_audio_bitrate_from_mpd(mpd_path)
                if kbps and int(kbps) > 0:
                    return True
            except (TypeError, ValueError):
                pass
        return False

    def get_all_mpd_paths(self, clip_path):
        # One select/open calls this from quality populate + preview — cache the
        # walk/repair result for the same folder so the UI thread does not pay twice.
        norm = os.path.normpath(clip_path) if clip_path else ""
        cached = getattr(self, "_mpd_paths_memo", None)
        if (
            isinstance(cached, tuple)
            and len(cached) == 2
            and cached[0] == norm
            and isinstance(cached[1], list)
        ):
            return list(cached[1])

        # Salvaged clips must resolve to session_salvage.mpd even when a stale
        # session_recovered.mpd (pointing at the corrupt init) is still on disk.
        salvaged = getattr(self, "_salvaged_clips", {}).get(norm)
        paths = list(salvaged) if salvaged else discovery.find_mpd_paths(clip_path)
        self._mpd_paths_memo = (norm, list(paths))
        return list(paths)

    def fix_steam_manifest(self, mpd_path):
        return repair.fix_steam_manifest(mpd_path)

    def recover_orphaned_clip(self, folder_path):
        return repair.recover_orphaned_clip(folder_path)

    def get_audio_bitrate_from_mpd(self, mpd_path):
        return mpd.get_audio_bitrate_kbps(mpd_path)

    def choose_destination(self):
        """ Select a custom folder to save the finished video """
        from steempeg.ui.settings_prefs import (
            apply_export_folder,
            default_export_dir,
            is_outside_default_rendered,
            normalize_export_folder,
            resolve_permanent_export_folder,
        )

        start = normalize_export_folder(
            getattr(self, "custom_destination", "") or ""
        ) or default_export_dir()
        folder = QFileDialog.getExistingDirectory(
            self.ui, "Select Destination Folder", start
        )
        if self._desktop_queue_settings_job() is not None:
            if folder:
                apply_export_folder(self, folder, persist=False)
            return
        if folder:
            folder = normalize_export_folder(folder)
            apply_export_folder(self, folder, persist=True)
            if is_outside_default_rendered(folder):
                try:
                    from steempeg.ui.message_dialog import steempeg_information

                    steempeg_information(
                        self.ui,
                        "Custom export folder",
                        "This folder is outside the default rendered_videos library.\n\n"
                        "Exports still work. The Rendered tab keeps scanning this path "
                        "while it is set, but «Open in Steempeg» after render is limited "
                        "to files inside rendered_videos.",
                    )
                except Exception:
                    pass
        else:
            # Cancel: keep permanent folder if set, else default rendered_videos.
            settings = {}
            if hasattr(self, "load_user_settings"):
                try:
                    settings = self.load_user_settings() or {}
                except Exception:
                    settings = {}
            apply_export_folder(
                self, resolve_permanent_export_folder(settings), persist=False
            )

        self.update_final_setup()

    def on_audio_only_toggled(self, checked):
        """ Disables video settings if audio-only mode is active """
        if checked and hasattr(self.ui, 'check_mute_audio'):
            self.ui.check_mute_audio.blockSignals(True)
            self.ui.check_mute_audio.setChecked(False)
            self.ui.check_mute_audio.blockSignals(False)

        if hasattr(self.ui, 'tab_video'):
            self.ui.tab_video.setEnabled(not checked)  # Freeze entire Video Tab
        self._sync_original_audio_controls()
        self.refresh_output_format_availability()
        self._mark_output_preset_custom()
        self._schedule_update_final_setup()

    def on_mute_audio_toggled(self, checked):
        """ Disables audio settings if video-only mode is active """
        if checked and hasattr(self.ui, 'check_audio_only'):
            self.ui.check_audio_only.blockSignals(True)
            self.ui.check_audio_only.setChecked(False)
            self.ui.check_audio_only.blockSignals(False)

        if hasattr(self.ui, 'tab_audio'):
            self.ui.tab_audio.setEnabled(not checked)  # Freeze entire Audio Tab
        self._sync_original_audio_controls()
        self.refresh_output_format_availability()
        self._mark_output_preset_custom()
        self.refresh_slider_if_needed()
        self._schedule_update_final_setup()

    def _rebuild_audio_bitrate_combo(self, *, keep_choice: bool = False) -> None:
        """Audio bitrate list around the source kbps; Original selected unless ``keep_choice``."""
        combo = getattr(self.ui, "combo_audio_bitrate", None)
        if combo is None:
            return
        orig = int(getattr(self, "current_orig_audio_bitrate", 192) or 192)
        prev = combo.currentText()
        bitrates = [
            (320, "320 kbps (Best Quality)"),
            (256, "256 kbps (High Quality)"),
            (192, "192 kbps (Good Quality)"),
            (160, "160 kbps"),
            (128, "128 kbps (Standard)"),
            (96, "96 kbps"),
            (64, "64 kbps (Bad)"),
            (32, "32 kbps (Very bad)"),
        ]
        # The first tier at or above the source still holds it without loss.
        ceiling = min((val for val, _ in bitrates if val >= orig), default=320)
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(f"{orig} kbps (Original)")
        for val, text in bitrates:
            combo.addItem(text)
            if val > ceiling:
                set_combo_item_enabled(
                    combo,
                    combo.count() - 1,
                    False,
                    tooltip=f"Source audio is {orig} kbps — cannot increase.",
                )
        combo.insertSeparator(combo.count())
        combo.addItem("⚙️ Custom Audio...")
        if keep_choice and prev and "(Original)" not in prev:
            idx = combo.findText(prev)
            if idx >= 0:
                combo.setCurrentIndex(idx)
        combo.blockSignals(False)
        self._sync_custom_combo_overlays()

    def _sync_custom_combo_overlays(self) -> None:
        """Keep custom FPS/bitrate overlays synced after signal-blocked combo updates."""
        from steempeg.ui.render_job_builder import sync_custom_combo_overlays

        sync_custom_combo_overlays(self, emit=False)

    def _schedule_real_audio_bitrate(self, mpd_path: str) -> None:
        """Replace the manifest's audio kbps (Steam always says 128) with the measured one."""
        self._audio_probe_gen = getattr(self, "_audio_probe_gen", 0) + 1
        gen = self._audio_probe_gen
        import threading

        def _worker():
            kbps = mpd.measure_audio_kbps(mpd_path)
            if kbps:
                QTimer.singleShot(0, self, lambda: self._apply_real_audio_bitrate(gen, kbps))

        threading.Thread(target=_worker, name="steempeg-audio-kbps", daemon=True).start()

    def _apply_real_audio_bitrate(self, gen: int, kbps: int) -> None:
        if gen != getattr(self, "_audio_probe_gen", 0):
            return
        if kbps == int(getattr(self, "current_orig_audio_bitrate", 0) or 0):
            return
        combo = getattr(self.ui, "combo_audio_bitrate", None)
        if combo is not None and combo.view().isVisible():
            # clear()/repopulate resets the popup model. Let the user finish
            # choosing before applying a late measurement; the generation check
            # also discards this retry if another clip is selected meanwhile.
            QTimer.singleShot(80, lambda: self._apply_real_audio_bitrate(gen, kbps))
            return
        self.current_orig_audio_bitrate = kbps
        self._rebuild_audio_bitrate_combo(keep_choice=True)
        if hasattr(self.ui, "label_abitrate"):
            self.ui.label_abitrate.setText(f"Audio Bitrate: {kbps} kbps")
        self._sync_original_audio_controls()
        self.update_final_setup()

    def _sync_original_audio_controls(self):
        """Freeze audio encode controls when Original is doing stream copy."""
        if not getattr(self, "_current_clip_has_audio", True):
            # No source audio — audio-only is impossible; video-only (mute) still works.
            for name in (
                "label_audio_format", "combo_audio_format", "label_audio_bitrate",
                "combo_audio_bitrate", "input_custom_abitrate", "check_audio_only",
            ):
                widget = getattr(self.ui, name, None)
                if widget is not None:
                    widget.setEnabled(False)
            return
        quality_text = self.ui.combo_quality.currentText() if hasattr(self.ui, 'combo_quality') else ""
        audio_only = self.ui.check_audio_only.isChecked() if hasattr(self.ui, 'check_audio_only') else False
        is_original_copy = is_direct_copy_text(quality_text) and "Target File" not in quality_text and not audio_only

        if is_original_copy and hasattr(self.ui, 'combo_audio_bitrate') and self.ui.combo_audio_bitrate.count() > 0:
            self.ui.combo_audio_bitrate.setCurrentIndex(0)

        tooltip = (
            "Direct Copy copies the audio stream without re-encoding."
            if is_original_copy else ""
        )
        for name in ("label_audio_format", "combo_audio_format", "label_audio_bitrate", "combo_audio_bitrate"):
            widget = getattr(self.ui, name, None)
            if widget is not None:
                widget.setEnabled(not is_original_copy)
                widget.setToolTip(tooltip)

        audio_fmt = self.ui.combo_audio_format.currentText() if hasattr(self.ui, "combo_audio_format") else "AAC"
        if not is_original_copy and audio_fmt == "Copy" and hasattr(self.ui, "combo_audio_format"):
            idx = self.ui.combo_audio_format.findText("AAC")
            if idx >= 0:
                self.ui.combo_audio_format.setCurrentIndex(idx)
            audio_fmt = "AAC"

        if not is_original_copy and audio_needs_bitrate(audio_fmt):
            for name in ("label_audio_bitrate", "combo_audio_bitrate"):
                widget = getattr(self.ui, name, None)
                if widget is not None:
                    widget.setEnabled(True)

    def _set_combo_encoder_direct_copy_mode(self, active: bool) -> None:
        """Toggle the disabled ``[Steempeg logo] Steempeg`` placeholder in ``combo_encoder``."""
        combo = getattr(self.ui, "combo_encoder", None)
        if combo is None:
            return
        combo.setIconSize(QSize(16, 16))
        if active:
            cur_data = combo.currentData(Qt.UserRole)
            if cur_data is not None and str(cur_data) != DIRECT_COPY_ENCODER_DATA:
                self._saved_real_encoder = (str(cur_data), combo.currentText())
            combo.blockSignals(True)
            placeholder_idx = -1
            for i in range(combo.count()):
                if str(combo.itemData(i, Qt.UserRole) or "") == DIRECT_COPY_ENCODER_DATA:
                    placeholder_idx = i
                    break
            if placeholder_idx < 0:
                combo.addItem(
                    encoder_combo_icon("steempeglogo", 16),
                    DIRECT_COPY_ENCODER_LABEL,
                    DIRECT_COPY_ENCODER_DATA,
                )
                placeholder_idx = combo.count() - 1
            combo.setCurrentIndex(placeholder_idx)
            combo.blockSignals(False)
            combo.setEnabled(False)
            combo.setToolTip(
                "Direct Copy does not use a video encoder. Turn on Re-encoding to choose an encoder."
            )
            return

        combo.blockSignals(True)
        for i in range(combo.count() - 1, -1, -1):
            if str(combo.itemData(i, Qt.UserRole) or "") == DIRECT_COPY_ENCODER_DATA:
                combo.removeItem(i)
        saved = getattr(self, "_saved_real_encoder", None)
        restored = False
        if saved and saved[0] and saved[0] != DIRECT_COPY_ENCODER_DATA:
            for i in range(combo.count()):
                if str(combo.itemData(i, Qt.UserRole) or "") == saved[0]:
                    combo.setCurrentIndex(i)
                    restored = True
                    break
            if not restored and saved[1]:
                for i in range(combo.count()):
                    if combo.itemText(i) == saved[1]:
                        combo.setCurrentIndex(i)
                        restored = True
                        break
        if not restored and combo.count() > 0 and combo.currentIndex() < 0:
            combo.setCurrentIndex(0)
        combo.blockSignals(False)
        combo.setEnabled(True)
        combo.setToolTip("")

    def _load_selected_encoder_devices(self) -> dict[str, str]:
        raw = getattr(self, "_selected_encoder_devices", None)
        if isinstance(raw, dict):
            return raw
        loaded: dict[str, str] = {}
        try:
            settings = self.load_user_settings() or {}
            saved = settings.get("selected_encoder_devices")
            if isinstance(saved, dict):
                loaded = {str(k): str(v) for k, v in saved.items() if k and v}
        except Exception:
            loaded = {}
        self._selected_encoder_devices = loaded
        return loaded

    def _selected_encoder_device_id(
        self, codec: str | None, display_name: str = ""
    ) -> str:
        from steempeg.core.hw_devices import encoder_family_for_codec

        family = encoder_family_for_codec(codec, display_name)
        if not family:
            return ""
        return str(self._load_selected_encoder_devices().get(family) or "")

    def _selected_encoder_device(
        self, codec: str | None = None, display_name: str = ""
    ):
        from steempeg.core.hw_devices import (
            devices_for_encoder,
            resolve_device_for_encoder,
        )

        if codec is None:
            saved = getattr(self, "_saved_real_encoder", None)
            display_name, codec = _real_encoder_from_combo(self.ui, saved)
        devices = devices_for_encoder(codec, display_name)
        return resolve_device_for_encoder(
            devices, self._selected_encoder_device_id(codec, display_name)
        )

    def _on_encoder_gpu_selected(
        self, codec: str, display_name: str, device
    ) -> None:
        from steempeg.core.hw_devices import encoder_family_for_codec

        if device is None or getattr(device, "locked", False):
            return
        family = encoder_family_for_codec(codec, display_name)
        if not family:
            return
        store = self._load_selected_encoder_devices()
        store[family] = str(device.device_id)
        try:
            settings = self.load_user_settings() or {}
            settings["selected_encoder_devices"] = dict(store)
            if hasattr(self, "save_user_settings"):
                self.save_user_settings(settings)
        except Exception:
            pass
        if codec and codec != DIRECT_COPY_ENCODER_DATA:
            self._saved_real_encoder = (str(codec), str(display_name or ""))
        if hasattr(self, "update_final_setup"):
            self.update_final_setup()

    def detect_gpu_and_set_encoder(self):
        """Probe the hardware encoders and fill the encoder dropdown."""
        if not hasattr(self.ui, 'combo_encoder'):
            return
        from steempeg.core.hw_devices import (
            detect_gpu_devices_by_family,
            devices_for_encoder,
        )
        from steempeg.ui.widgets.encoder_gpu_flyout import install_encoder_gpu_flyout

        combo = self.ui.combo_encoder
        combo.clear()
        combo.setIconSize(QSize(16, 16))
        self._load_selected_encoder_devices()
        detect_gpu_devices_by_family()

        logging.info("Starting silent hardware encoder probe...")
        encoders = capabilities.detect_supported_encoders()
        logging.info(f"Probe done. Available: {[name for name, _ in encoders]}")
        for display_name, codec in encoders:
            vendor_key = encoder_vendor_logo_key(str(codec or ""), str(display_name or ""))
            icon = encoder_combo_icon(vendor_key, 16) if vendor_key else QIcon()
            combo.addItem(icon, display_name, codec)

        install_encoder_gpu_flyout(
            combo,
            get_devices=devices_for_encoder,
            get_selected_id=self._selected_encoder_device_id,
            on_select=self._on_encoder_gpu_selected,
        )

        # Prefer NVENC / AMF / QSV — never default to CPU when HW is present.
        idx = capabilities.preferred_encoder_index(encoders)
        combo.setCurrentIndex(idx)
        if encoders:
            self._saved_real_encoder = (str(encoders[idx][1]), str(encoders[idx][0]))
        logging.info(
            "Default encoder → %s",
            encoders[idx][0] if encoders else "?",
        )
        if hasattr(self.ui, "combo_quality"):
            q_text = self.ui.combo_quality.currentText() or ""
            if is_direct_copy_text(q_text) and "Target File Size" not in q_text:
                self._set_combo_encoder_direct_copy_mode(True)
        self.refresh_encode_speed_options()

    def refresh_encode_speed_options(self, preferred_id: str | None = None) -> None:
        """Fill encode-speed presets for the active codec + encoder pair."""
        ui = self.ui
        if not hasattr(ui, "combo_encode_speed"):
            return

        current_id = preferred_id
        if current_id is None:
            data = ui.combo_encode_speed.currentData(Qt.UserRole)
            if data:
                current_id = str(data)

        codec_raw = ui.combo_codec.currentText() if hasattr(ui, "combo_codec") else ""
        _enc_disp, enc_data = _real_encoder_from_combo(
            ui, getattr(self, "_saved_real_encoder", None)
        )
        resolved = resolve_video_encoder(
            codec_raw,
            str(enc_data) if enc_data else "libx264",
            capabilities.av1_encoder_available(),
        )
        hint = encode_speed_hint(encoder_family(resolved))

        ui.combo_encode_speed.blockSignals(True)
        ui.combo_encode_speed.clear()
        for opt in ENCODE_SPEED_OPTIONS:
            ui.combo_encode_speed.addItem(opt.label, opt.id)

        target = normalize_encode_speed(current_id)
        idx = ui.combo_encode_speed.findData(target, Qt.UserRole)
        if idx >= 0:
            ui.combo_encode_speed.setCurrentIndex(idx)

        ui.combo_encode_speed.setToolTip(hint)
        if hasattr(ui, "label_encode_speed"):
            ui.label_encode_speed.setToolTip(hint)
        ui.combo_encode_speed.blockSignals(False)

    def populate_output_format_combos(self) -> None:
        """Fill container / codec / audio / preset dropdowns (post-restyle)."""
        ui = self.ui
        optional = set(capabilities.detect_optional_video_codecs())

        if hasattr(ui, "combo_codec"):
            ui.combo_codec.clear()
            for item in VIDEO_CODEC_ITEMS:
                if item == "AV1" and "AV1" not in optional:
                    continue
                if item == "VP9" and "VP9" not in optional:
                    continue
                ui.combo_codec.addItem(item)
            if ui.combo_codec.count():
                ui.combo_codec.setCurrentIndex(0)

        if hasattr(ui, "combo_audio_format"):
            ui.combo_audio_format.clear()
            for fmt in AUDIO_FORMATS:
                ui.combo_audio_format.addItem(fmt)

        if hasattr(ui, "combo_container"):
            ui.combo_container.clear()
            for container in CONTAINERS:
                ui.combo_container.addItem(container)

        if hasattr(ui, "combo_output_preset"):
            ui.combo_output_preset.clear()
            ui.combo_output_preset.addItem("Custom")
            for name in OUTPUT_PRESETS:
                ui.combo_output_preset.addItem(name)

        self.refresh_output_format_availability()

    def refresh_output_format_availability(self) -> None:
        """Grey invalid container/codec/audio pairs; toggle lossless audio bitrate."""
        ui = self.ui
        no_video = not getattr(self, "_current_source_has_video", True)
        no_audio = not getattr(self, "_current_clip_has_audio", True)
        if no_video:
            if hasattr(ui, "check_audio_only") and not ui.check_audio_only.isChecked():
                ui.check_audio_only.blockSignals(True)
                ui.check_audio_only.setChecked(True)
                ui.check_audio_only.blockSignals(False)
            if hasattr(ui, "check_mute_audio") and ui.check_mute_audio.isChecked():
                ui.check_mute_audio.blockSignals(True)
                ui.check_mute_audio.setChecked(False)
                ui.check_mute_audio.blockSignals(False)
            no_audio = False
        elif no_audio and hasattr(ui, "check_audio_only") and ui.check_audio_only.isChecked():
            ui.check_audio_only.blockSignals(True)
            ui.check_audio_only.setChecked(False)
            ui.check_audio_only.blockSignals(False)
        container = ui.combo_container.currentText() if hasattr(ui, "combo_container") else "MP4"
        codec = ui.combo_codec.currentText() if hasattr(ui, "combo_codec") else ""
        audio_fmt = ui.combo_audio_format.currentText() if hasattr(ui, "combo_audio_format") else "AAC"
        audio_only = ui.check_audio_only.isChecked() if hasattr(ui, "check_audio_only") else False
        mute = ui.check_mute_audio.isChecked() if hasattr(ui, "check_mute_audio") else False
        quality_text = ui.combo_quality.currentText() if hasattr(ui, "combo_quality") else ""
        is_original_copy = (
            is_direct_copy_text(quality_text) and "Target File" not in quality_text and not audio_only
        )
        src_v_codec = str(getattr(self, "_current_source_video_codec", "") or "")
        src_a_codec = str(getattr(self, "_current_source_audio_codec", "") or "")

        _tip_webm_copy = (
            "Direct Copy preserves the source streams. "
            "Pick a container that supports them (e.g. MKV)."
        )
        _tip_wav_mp4 = "WAV (PCM) does not fit in MP4 — use MKV/MOV or pick AAC/FLAC."
        _tip_wav_webm = "WebM only supports Opus/Vorbis audio — not WAV."

        if hasattr(ui, "combo_container"):
            for i in range(ui.combo_container.count()):
                c = ui.combo_container.itemText(i)
                ok = is_valid_output_combo(
                    c, codec, audio_fmt, audio_only=audio_only, mute_audio=mute,
                    stream_copy=is_original_copy,
                    source_video_codec=src_v_codec,
                    source_audio_codec=src_a_codec,
                )
                tip = ""
                if not ok and is_original_copy and c == "WebM":
                    tip = _tip_webm_copy
                set_combo_item_enabled(ui.combo_container, i, ok, tooltip=tip)

        if hasattr(ui, "combo_codec"):
            for i in range(ui.combo_codec.count()):
                ctext = ui.combo_codec.itemText(i)
                ok = is_valid_output_combo(
                    container, ctext, audio_fmt, audio_only=audio_only, mute_audio=mute,
                    stream_copy=is_original_copy,
                    source_video_codec=src_v_codec,
                    source_audio_codec=src_a_codec,
                )
                set_combo_item_enabled(ui.combo_codec, i, ok)

        if hasattr(ui, "combo_audio_format"):
            for i in range(ui.combo_audio_format.count()):
                afmt = ui.combo_audio_format.itemText(i)
                ok = is_valid_output_combo(
                    container, codec, afmt, audio_only=audio_only, mute_audio=mute,
                    stream_copy=is_original_copy,
                    source_video_codec=src_v_codec,
                    source_audio_codec=src_a_codec,
                )
                if afmt == "Copy" and not is_original_copy and not no_video:
                    ok = False
                tip = ""
                if not ok and afmt == "WAV":
                    if normalize_container(container) == "MP4":
                        tip = _tip_wav_mp4
                    elif normalize_container(container) == "WebM":
                        tip = _tip_wav_webm
                set_combo_item_enabled(ui.combo_audio_format, i, ok, tooltip=tip)

        needs_bitrate = audio_needs_bitrate(audio_fmt) and not is_original_copy
        bitrate_enabled = needs_bitrate and (audio_only or not mute)
        for name in ("label_audio_bitrate", "combo_audio_bitrate"):
            widget = getattr(ui, name, None)
            if widget is not None:
                widget.setEnabled(bitrate_enabled)
        if hasattr(ui, "input_custom_abitrate"):
            ui.input_custom_abitrate.setEnabled(bitrate_enabled)

        # Source has no video track: keep audio-only locked on and video tab off.
        if no_video:
            for name in ("check_audio_only", "check_mute_audio"):
                widget = getattr(ui, name, None)
                if widget is not None:
                    widget.setEnabled(False)
            for name in ("label_audio_format", "combo_audio_format"):
                widget = getattr(ui, name, None)
                if widget is not None:
                    widget.setEnabled(True)
            if hasattr(ui, "tab_video"):
                ui.tab_video.setEnabled(False)
            if hasattr(ui, "tab_audio"):
                ui.tab_audio.setEnabled(True)
        # Source has no audio track: audio-only is off-limits; video-only export still works.
        elif no_audio:
            for name in (
                "combo_audio_format", "combo_audio_bitrate", "label_audio_format",
                "label_audio_bitrate", "input_custom_abitrate", "check_audio_only",
            ):
                widget = getattr(ui, name, None)
                if widget is not None:
                    widget.setEnabled(False)
            if hasattr(ui, "check_mute_audio"):
                ui.check_mute_audio.setEnabled(True)
            if hasattr(ui, "label_abitrate"):
                ui.label_abitrate.setText("Audio Bitrate: None (no audio track)")
            if mute and hasattr(ui, "tab_audio"):
                ui.tab_audio.setEnabled(False)
            elif hasattr(ui, "tab_audio"):
                ui.tab_audio.setEnabled(True)
            if hasattr(ui, "tab_video"):
                ui.tab_video.setEnabled(True)
        else:
            for name in ("check_audio_only", "check_mute_audio"):
                widget = getattr(ui, name, None)
                if widget is not None:
                    widget.setEnabled(True)
            if hasattr(ui, "tab_video"):
                ui.tab_video.setEnabled(not audio_only)
            if hasattr(ui, "tab_audio"):
                ui.tab_audio.setEnabled(not mute)

        if self._fix_invalid_output_combo():
            self._mark_output_preset_custom()
            if hasattr(self, "refresh_encode_speed_options"):
                self.refresh_encode_speed_options()

    def _output_mode_flags(self) -> tuple[str, str, str, bool, bool, bool]:
        """Current container/codec/audio and mode flags for validation."""
        ui = self.ui
        container = ui.combo_container.currentText() if hasattr(ui, "combo_container") else "MP4"
        codec = ui.combo_codec.currentText() if hasattr(ui, "combo_codec") else ""
        audio_fmt = ui.combo_audio_format.currentText() if hasattr(ui, "combo_audio_format") else "AAC"
        audio_only = ui.check_audio_only.isChecked() if hasattr(ui, "check_audio_only") else False
        mute = ui.check_mute_audio.isChecked() if hasattr(ui, "check_mute_audio") else False
        quality_text = ui.combo_quality.currentText() if hasattr(ui, "combo_quality") else ""
        is_original_copy = (
            is_direct_copy_text(quality_text) and "Target File" not in quality_text and not audio_only
        )
        return container, codec, audio_fmt, audio_only, mute, is_original_copy

    def _fix_invalid_output_combo(self) -> bool:
        """Snap container/codec/audio to the first valid enabled triple."""
        ui = self.ui
        container, codec, audio_fmt, audio_only, mute, is_original_copy = self._output_mode_flags()
        src_v_codec = str(getattr(self, "_current_source_video_codec", "") or "")
        src_a_codec = str(getattr(self, "_current_source_audio_codec", "") or "")
        if is_valid_output_combo(
            container, codec, audio_fmt,
            audio_only=audio_only, mute_audio=mute, stream_copy=is_original_copy,
            source_video_codec=src_v_codec, source_audio_codec=src_a_codec,
        ):
            return False

        changed = False
        for combo_name, field in (
            ("combo_audio_format", "audio"),
            ("combo_codec", "codec"),
            ("combo_container", "container"),
        ):
            combo = getattr(ui, combo_name, None)
            if combo is None:
                continue
            model = combo.model()
            for i in range(combo.count()):
                if model is not None:
                    item = model.item(i)
                    if item is not None and not item.isEnabled():
                        continue
                text = combo.itemText(i)
                test_c, test_codec, test_a = container, codec, audio_fmt
                if field == "audio":
                    test_a = text
                elif field == "codec":
                    test_codec = text
                else:
                    test_c = text
                if is_valid_output_combo(
                    test_c, test_codec, test_a,
                    audio_only=audio_only, mute_audio=mute, stream_copy=is_original_copy,
                    source_video_codec=src_v_codec, source_audio_codec=src_a_codec,
                ):
                    if combo.currentIndex() != i:
                        combo.blockSignals(True)
                        combo.setCurrentIndex(i)
                        combo.blockSignals(False)
                        changed = True
                    container, codec, audio_fmt = test_c, test_codec, test_a
                    break
            if is_valid_output_combo(
                container, codec, audio_fmt,
                audio_only=audio_only, mute_audio=mute, stream_copy=is_original_copy,
                source_video_codec=src_v_codec, source_audio_codec=src_a_codec,
            ):
                break
        return changed

    def _mark_output_preset_custom(self) -> None:
        if getattr(self, "_applying_output_preset", False):
            return
        combo = getattr(self.ui, "combo_output_preset", None)
        if combo is None:
            return
        idx = combo.findText("Custom")
        if idx >= 0 and combo.currentIndex() != idx:
            combo.blockSignals(True)
            combo.setCurrentIndex(idx)
            combo.blockSignals(False)

    def on_output_preset_changed(self, text: str) -> None:
        preset = OUTPUT_PRESETS.get((text or "").strip())
        if not preset:
            if (text or "").strip() == "Custom":
                self._reset_export_to_custom_defaults()
            self.refresh_output_format_availability()
            self._sync_original_audio_controls()
            self.update_final_setup()
            return

        ui = self.ui
        quality_text = ui.combo_quality.currentText() if hasattr(ui, "combo_quality") else ""
        audio_only = ui.check_audio_only.isChecked() if hasattr(ui, "check_audio_only") else False
        is_original_copy = (
            is_direct_copy_text(quality_text) and "Target File" not in quality_text and not audio_only
        )

        self._applying_output_preset = True
        blockers = []
        for name in (
            "combo_container",
            "combo_codec",
            "combo_audio_format",
            "check_audio_only",
            "check_mute_audio",
        ):
            w = getattr(ui, name, None)
            if w is not None and hasattr(w, "blockSignals"):
                w.blockSignals(True)
                blockers.append(w)

        try:
            if hasattr(ui, "combo_container"):
                idx = find_enabled_combo_text(ui.combo_container, preset["container"])
                if idx >= 0:
                    ui.combo_container.setCurrentIndex(idx)
            if not is_original_copy:
                if hasattr(ui, "combo_codec"):
                    idx = find_enabled_combo_text(ui.combo_codec, preset["codec"])
                    if idx >= 0:
                        ui.combo_codec.setCurrentIndex(idx)
                if hasattr(ui, "combo_audio_format"):
                    idx = find_enabled_combo_text(ui.combo_audio_format, preset["audio"])
                    if idx >= 0:
                        ui.combo_audio_format.setCurrentIndex(idx)
            if hasattr(ui, "check_audio_only") and ui.check_audio_only.isChecked():
                ui.check_audio_only.setChecked(False)
            if hasattr(ui, "check_mute_audio") and ui.check_mute_audio.isChecked():
                ui.check_mute_audio.setChecked(False)
            if hasattr(ui, "tab_video"):
                ui.tab_video.setEnabled(True)
            if hasattr(ui, "tab_audio"):
                ui.tab_audio.setEnabled(True)
        finally:
            for w in blockers:
                w.blockSignals(False)
            self._applying_output_preset = False

        self.refresh_output_format_availability()
        self._sync_original_audio_controls()
        self.update_final_setup()
