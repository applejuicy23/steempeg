"""Tests for dash summary formatting, encoder vendor logo helpers, and Trim Advanced UI."""
from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication, QFrame, QPushButton

from steempeg.render.queue import RenderJobSettings
from steempeg.render.queue_display import (
    dash_job_summary_parts,
    encoder_vendor_logo_key,
    format_dash_job_summary,
    format_direct_quality_fps,
    format_job_preset,
)
from steempeg.ui import ui_theme as ut
from steempeg.ui.icon_assets import encoder_vendor_pixmap
from steempeg.ui.player.controls.timeline import TimelineCanvas
from steempeg.ui.trim_advanced_dialog import TrimAdvancedDialog
from steempeg.ui.widgets.elided_label import ElidedLabel
from steempeg.ui.widgets.pro_badge import ProBadge


class DashSummaryFormattingTests(unittest.TestCase):
    """Pure-Python tests for encoder vendor lookup and dash summary strings."""

    def test_encoder_vendor_logo_key_mappings(self) -> None:
        self.assertEqual(encoder_vendor_logo_key("h264_nvenc", "NVENC (NVIDIA GPU)"), "nvidialogo")
        self.assertEqual(encoder_vendor_logo_key("hevc_amf", "AMF (AMD GPU)"), "amdlogo")
        self.assertEqual(encoder_vendor_logo_key("hevc_qsv", "QuickSync (Intel GPU)"), "intellogo")
        self.assertEqual(encoder_vendor_logo_key("hevc_vaapi", "VAAPI (Linux GPU)"), "vaapilogo")
        self.assertEqual(encoder_vendor_logo_key("libx264", "CPU (Software)"), "cpulogo")
        self.assertEqual(encoder_vendor_logo_key("libx265", ""), "cpulogo")
        self.assertEqual(encoder_vendor_logo_key("libsvtav1", ""), "cpulogo")
        self.assertIsNone(encoder_vendor_logo_key("", ""))

    def test_format_direct_quality_fps(self) -> None:
        self.assertEqual(
            format_direct_quality_fps("Direct Copy (Lossless, 1440p)", "60 FPS"),
            "Direct, 1440p60",
        )
        self.assertEqual(
            format_direct_quality_fps("Direct Copy (Lossless)", "60 FPS", source_height=1080),
            "Direct, 1080p60",
        )
        self.assertEqual(
            format_direct_quality_fps("Direct Copy (Lossless, 1080p)", ""),
            "Direct, 1080p",
        )
        self.assertEqual(
            format_direct_quality_fps("Direct Copy (Lossless)", "30 FPS"),
            "Direct, 30 FPS",
        )
        self.assertEqual(format_direct_quality_fps("Direct Copy (Lossless)", ""), "Direct")

    def test_dash_summary_separator_and_vendor_parts(self) -> None:
        direct_settings = RenderJobSettings(
            quality_text="Direct Copy (Lossless, 1440p)",
            fps_text="60 FPS",
            bitrate_text="Original",
            codec_text="H.265 (HEVC)",
            orig_video_mbps=22.0,
            encoder_codec="hevc_nvenc",
            encoder_display="NVENC (NVIDIA GPU)",
        )
        self.assertEqual(
            format_job_preset(direct_settings),
            "Direct, 1440p60 · 22.0 Mbps · H.265",
        )
        self.assertEqual(
            format_dash_job_summary("CS2", direct_settings),
            "CS2  >>  Direct, 1440p60  •  22.0 Mbps  •  H.265",
        )
        prefix, vendor, suffix, full = dash_job_summary_parts("CS2", direct_settings)
        self.assertEqual(vendor, "steempeglogo")
        self.assertEqual(prefix, "CS2  >>  Direct, 1440p60  •  22.0 Mbps  •  ")
        self.assertEqual(suffix, "H.265")
        self.assertEqual(full, "CS2  >>  Direct, 1440p60  •  22.0 Mbps  •  H.265")

        enc_settings = RenderJobSettings(
            quality_text="1440p (High)",
            fps_text="60 FPS",
            bitrate_text="High - 22.0 Mbps",
            codec_text="H.265 (HEVC)",
            encoder_codec="hevc_nvenc",
            encoder_display="NVENC (NVIDIA GPU)",
        )
        self.assertEqual(
            format_dash_job_summary("CS2", enc_settings),
            "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265",
        )
        prefix, vendor, suffix, full = dash_job_summary_parts("CS2", enc_settings)
        self.assertEqual(vendor, "nvidialogo")
        self.assertEqual(prefix, "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  ")
        self.assertEqual(suffix, "H.265")
        self.assertEqual(full, "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265")

        muted_settings = RenderJobSettings(
            quality_text="1080p",
            fps_text="30 FPS",
            bitrate_text="Standard - 10.0 Mbps",
            codec_text="H.264 (AVC)",
            encoder_codec="libx264",
            encoder_display="CPU (Software)",
            mute_audio=True,
        )
        prefix, vendor, suffix, _full = dash_job_summary_parts("Apex", muted_settings)
        self.assertEqual(vendor, "cpulogo")
        self.assertEqual(prefix, "Apex  >>  1080p, 30 FPS  •  10.0 Mbps  •  ")
        self.assertEqual(suffix, "H.264  •  muted")

    def test_probe_clip_render_defaults_and_payload_keep_dash_codec_for_direct_copy(self) -> None:
        from steempeg.ui.render_job_builder import (
            QueueAddPayload,
            build_render_job_from_payload,
            probe_clip_render_defaults,
        )

        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "clip_730_20261126_192642")
            mpd_dir = os.path.join(clip_dir, "video", "fg_730_20261126_192628")
            os.makedirs(mpd_dir)
            mpd_path = os.path.join(mpd_dir, "session.mpd")
            with open(mpd_path, "w", encoding="utf-8") as handle:
                handle.write(
                    '<MPD mediaPresentationDuration="PT14S">'
                    '<AdaptationSet mimeType="audio/mp4"><Representation codecs="mp4a.40.2" bandwidth="174000"/></AdaptationSet>'
                    '<AdaptationSet mimeType="video/mp4"><Representation codecs="hev1.2.4.L123.B0" height="1404" frameRate="60/1" bandwidth="24000000"/></AdaptationSet>'
                    "</MPD>"
                )

            defaults = probe_clip_render_defaults(clip_dir, mpds=[mpd_path], allow_ffprobe=False)
            self.assertEqual(defaults["codec_text"], "H.265 (HEVC)")
            self.assertEqual(defaults["source_video_codec"], "hevc")

            payload = QueueAddPayload(
                clip_path=clip_dir,
                same_preview=False,
                settings=None,
                encoder_codec="hevc_nvenc",
                encoder_display="NVENC (NVIDIA GPU)",
                encode_speed="balanced",
                meta={"game_name": "Counter-Strike 2"},
                cache_dir=tmp,
                current_game_icon="",
                is_cured=False,
                salvage_mpds=[],
                trim={},
                clip_memory={},
                existing_export=None,
                output_basename="out",
                save_dir=tmp,
            )
            job = build_render_job_from_payload(payload)
            self.assertIsNotNone(job)
            self.assertEqual(job.settings.codec_text, "H.265 (HEVC)")
            self.assertEqual(job.settings.source_video_codec, "hevc")
            _prefix, vendor, suffix, _full = dash_job_summary_parts(job.game_name, job.settings)
            self.assertEqual(vendor, "steempeglogo")
            self.assertEqual(suffix, "H.265")

            # Also check AVC1 detection and queue_display source_video_codec fallback.
            avc_mpd = os.path.join(mpd_dir, "avc.mpd")
            with open(avc_mpd, "w", encoding="utf-8") as handle:
                handle.write('<MPD><Representation codecs="avc1.640028" height="1080"/></MPD>')
            avc_defaults = probe_clip_render_defaults(clip_dir, mpds=[avc_mpd], allow_ffprobe=False)
            self.assertEqual(avc_defaults["codec_text"], "H.264 (AVC)")
            self.assertEqual(avc_defaults["source_video_codec"], "h264")

            fallback_settings = RenderJobSettings(
                quality_text="Direct Copy (Lossless, 1404p)",
                fps_text="60 FPS (Original)",
                bitrate_text="24.0 Mbps (Original)",
                codec_text="",
                source_video_codec="hevc",
            )
            _p2, vendor2, suffix2, _f2 = dash_job_summary_parts("CS2", fallback_settings)
            self.assertEqual(vendor2, "steempeglogo")
            self.assertEqual(suffix2, "H.265")


class DashSummaryAndTrimQtTests(unittest.TestCase):
    """Offscreen Qt tests for placeholder vendor logos, ElidedLabel, and TA redesign."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _flush() -> None:
        QApplication.processEvents()

    def test_encoder_vendor_pixmap_placeholder_and_asset_override(self) -> None:
        from steempeg.ui.icon_assets import dash_chevrons_pixmap, dash_preset_mode_pixmap

        chev = dash_chevrons_pixmap(12, dpr=2.0)
        self.assertFalse(chev.isNull())
        self.assertFalse(dash_preset_mode_pixmap("direct", 15, dpr=2.0).isNull())
        self.assertFalse(dash_preset_mode_pixmap("original", 15, dpr=2.0).isNull())
        self.assertTrue(dash_preset_mode_pixmap("1440p", 15, dpr=2.0).isNull())
        self.assertTrue(dash_preset_mode_pixmap(None, 15, dpr=2.0).isNull())
        for key in (
            "steempeglogo",
            "nvidialogo",
            "amdlogo",
            "intellogo",
            "cpulogo",
            "vaapilogo",
        ):
            pix = encoder_vendor_pixmap(key, 16, dpr=2.0)
            self.assertFalse(pix.isNull(), key)
            self.assertGreaterEqual(pix.width(), 16)
            self.assertGreaterEqual(pix.height(), 16)
        intel = encoder_vendor_pixmap("intellogo", 16, dpr=2.0)
        self.assertGreater(intel.width(), intel.height())
        cpu = encoder_vendor_pixmap("cpulogo", 16, dpr=2.0)
        amd = encoder_vendor_pixmap("amdlogo", 16, dpr=2.0)
        self.assertGreater(cpu.height(), amd.height())
        self.assertTrue(encoder_vendor_pixmap(None, 16).isNull())

        with tempfile.TemporaryDirectory() as tmp:
            asset = os.path.join(tmp, "nvidialogo.png")
            pm = QPixmap(24, 24)
            pm.fill(Qt.GlobalColor.green)
            self.assertTrue(pm.save(asset))
            with patch("steempeg.ui.icon_assets.get_resource_path", return_value=asset):
                loaded = encoder_vendor_pixmap("nvidialogo", 16, dpr=2.0)
                self.assertFalse(loaded.isNull())

    def test_elided_label_rich_summary_and_clear(self) -> None:
        from steempeg.ui.icon_assets import dash_chevrons_pixmap, dash_preset_mode_pixmap

        lbl = ElidedLabel()
        lbl.resize(420, 24)
        lbl.show()
        chev = dash_chevrons_pixmap(12, dpr=2.0)
        rocket = dash_preset_mode_pixmap("direct", 15, dpr=2.0)
        icon = encoder_vendor_pixmap("nvidialogo", 16, dpr=2.0)
        # Re-encode with both chevron separator and vendor logo.
        lbl.set_rich_summary(
            "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  ",
            icon,
            "H.265",
            full_text="CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265",
            sep_icon=chev,
        )
        self.assertEqual(lbl.text(), "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265")
        self.assertIsNotNone(lbl._inline_icon)
        self.assertIsNotNone(lbl._inline_sep_icon)
        self.assertIsNone(lbl._inline_preset_icon)
        lbl.grab()  # exercises rich paintEvent offscreen

        # Direct Copy with chevron separator, rocket preset icon, and Steempeg logo.
        lbl.set_rich_summary(
            "CS2  >>  Direct, 1440p60  •  22.0 Mbps  •  H.265",
            None,
            "",
            full_text="CS2  >>  Direct, 1440p60  •  22.0 Mbps  •  H.265",
            sep_icon=chev,
            preset_icon=rocket,
        )
        self.assertIsNone(lbl._inline_icon)
        self.assertIsNotNone(lbl._inline_sep_icon)
        self.assertIsNotNone(lbl._inline_preset_icon)
        lbl.grab()

        lbl.setText("Select a clip to continue...")
        self.assertIsNone(lbl._inline_icon)
        self.assertIsNone(lbl._inline_sep_icon)
        self.assertIsNone(lbl._inline_preset_icon)
        self.assertEqual(lbl.text(), "Select a clip to continue...")

    def test_trim_advanced_redesign_cards_badges_inline_delete_and_themes(self) -> None:
        canvas = TimelineCanvas()
        canvas.set_duration(30_000)
        dlg = TrimAdvancedDialog(canvas.trim_controller)
        try:
            dlg.show()
            self._flush()

            # Authentic 3-card layout with divided header/body/footer bands.
            self.assertIsInstance(dlg.findChild(QFrame, "trimSegmentsCard"), QFrame)
            self.assertIsInstance(dlg.findChild(QFrame, "trimEditorCard"), QFrame)
            self.assertIsInstance(dlg.findChild(QFrame, "trimSequencePanel"), QFrame)
            seg_hdr = dlg.findChild(QFrame, "trimSegmentsHeader")
            seg_ftr = dlg.findChild(QFrame, "trimSegmentsFooter")
            ed_hdr = dlg.findChild(QFrame, "trimEditorHeader")
            ed_ftr = dlg.findChild(QFrame, "trimEditorFooter")
            for band in (seg_hdr, seg_ftr, ed_hdr, ed_ftr):
                self.assertIsInstance(band, QFrame)
            self.assertFalse(hasattr(dlg, "_lbl_summary"))
            self.assertFalse(hasattr(dlg, "_lbl_start_bounds"))
            self.assertFalse(hasattr(dlg, "_lbl_end_bounds"))

            # Lighter table header matches Render Settings panel while keeping host selector.
            self.assertIn("QTableWidget#trimSegmentTable", dlg._table.styleSheet())
            self.assertIn(ut.neo_settings_panel_background(), dlg._table.styleSheet())

            # Timecode inputs match Preset name chrome and paint a centered clock (no QAction).
            preset_qss = ut.presets_line_edit_stylesheet()
            for edit in (dlg._start_edit, dlg._end_edit):
                self.assertIn("font-weight: bold", edit.styleSheet())
                self.assertIn("border-radius: 8px", edit.styleSheet())
                self.assertEqual(edit.styleSheet(), preset_qss)
                self.assertEqual(len(edit.actions()), 0)

            # Sequence list uses Steempeg capsule vertical scrollbar.
            from steempeg.ui.widgets.vertical_scrollbar import SteempegVerticalScrollBar

            self.assertIsInstance(dlg._seq_list.verticalScrollBar(), SteempegVerticalScrollBar)

            # Exactly one ProBadge — on Sequence Rendering, NOT on TA title header.
            badges = dlg.findChildren(ProBadge)
            self.assertEqual(len(badges), 1)
            self.assertTrue(dlg._seq_frame.isAncestorOf(badges[0]))

            # Inline delete button removes the matching segment cleanly.
            canvas.trim_controller.add_segment(1_000, 5_000)
            canvas.trim_controller.add_segment(10_000, 15_000)
            self._flush()
            self.assertEqual(seg_hdr.height(), ed_hdr.height())
            self.assertEqual(seg_ftr.height(), ed_ftr.height())
            self.assertEqual(dlg._start_edit.height(), dlg._btn_start_playhead.height())
            self.assertEqual(dlg._end_edit.height(), dlg._btn_end_playhead.height())
            self.assertEqual(dlg._table.columnCount(), 5)
            self.assertEqual(dlg._lbl_segments_title.text(), "Segments (2)")
            self.assertEqual(dlg._table.item(0, 0).text(), "Trim #1")
            self.assertIn("ID:", dlg._ed_title.toolTip())
            self.assertIn("Duration:", dlg._ed_title.toolTip())
            self.assertFalse(dlg._lbl_validation.isVisible())

            first_host = dlg._table.cellWidget(0, 4)
            self.assertIsNotNone(first_host)
            del_btn = first_host.findChild(QPushButton, "trimRowDeleteBtn")
            self.assertIsNotNone(del_btn)
            first_id = canvas.trim_controller.segments[0].id
            del_btn.click()
            self._flush()
            self.assertEqual(len(canvas.trim_controller.segments), 1)
            self.assertNotEqual(canvas.trim_controller.segments[0].id, first_id)
            self.assertEqual(dlg._lbl_segments_title.text(), "Segments (1)")

            # Export combo uses Sorting-matching compact stylesheet.
            from steempeg.ui.widgets.combo_chrome import compact_combo_stylesheet

            self.assertIn(
                compact_combo_stylesheet(settings_popup=True),
                dlg._combo_export_mode.styleSheet(),
            )

            # Theme switching re-applies cleanly across all Steempeg palettes.
            prev_theme = ut.get_ui_theme()
            try:
                for theme in (
                    ut.UI_THEME_DEFAULT,
                    ut.UI_THEME_TRUE_DARK,
                    ut.UI_THEME_TRUE_DARK_OLED,
                ):
                    ut.apply_palette(theme)
                    dlg.apply_ui_theme_chrome()
                    self._flush()
            finally:
                ut.apply_palette(prev_theme)
                dlg.apply_ui_theme_chrome()
        finally:
            dlg.close()
            canvas.close()

    def test_sequence_rendering_fits_six_chips_per_row_with_pro(self) -> None:
        from steempeg.ui.widgets.vertical_scrollbar import SteempegVerticalScrollBar

        canvas = TimelineCanvas()
        canvas.set_duration(200_000)
        for i in range(11):
            start = i * 15_000
            canvas.trim_controller.add_segment(start, start + 10_000)

        with patch("steempeg.ui.render_pro_controls.pro_enabled", return_value=True):
            dlg = TrimAdvancedDialog(canvas.trim_controller, app=object())
            try:
                dlg.show()
                dlg._seq_list.doItemsLayout()
                self._flush()
                dlg._seq_list.doItemsLayout()
                self._flush()

                self.assertEqual(dlg._seq_list.count(), 11)
                self.assertIsInstance(
                    dlg._seq_list.verticalScrollBar(), SteempegVerticalScrollBar
                )
                row1_y = dlg._seq_list.visualItemRect(dlg._seq_list.item(0)).y()
                for idx in range(6):
                    rect = dlg._seq_list.visualItemRect(dlg._seq_list.item(idx))
                    self.assertEqual(
                        rect.y(),
                        row1_y,
                        f"chip {idx} wrapped unexpectedly: {rect} vs row1_y={row1_y}",
                    )
                chip6_rect = dlg._seq_list.visualItemRect(dlg._seq_list.item(6))
                self.assertGreater(chip6_rect.y(), row1_y)
            finally:
                dlg.close()
                canvas.close()

    def test_trim_advanced_no_vertical_shift_on_open(self) -> None:
        canvas = TimelineCanvas()
        canvas.set_duration(200_000)
        for i in range(11):
            canvas.trim_controller.add_segment(i * 15_000, i * 15_000 + 10_000)

        with patch("steempeg.ui.render_pro_controls.pro_enabled", return_value=True):
            dlg = TrimAdvancedDialog(canvas.trim_controller, app=object())
            try:
                dlg.show()
                y_show = dlg._seq_frame.y()
                h_show = dlg._seq_frame.height()
                self._flush()
                self._flush()
                self.assertEqual(dlg._seq_frame.y(), y_show)
                self.assertEqual(dlg._seq_frame.height(), h_show)
            finally:
                dlg.close()
                canvas.close()

    def test_trim_tools_fade_out_interrupted_by_reactivate_stays_visible(self) -> None:
        from types import SimpleNamespace
        from PySide6.QtWidgets import QWidget

        from steempeg.ui.player.controls.adaptive_trim_tools import (
            _apply_trim_tools_visibility,
            _ensure_footer_overlay_visible,
        )
        from steempeg.ui.player.controls.footer_pill_anim import (
            animate_footer_overlay_widget,
        )

        host = QWidget()
        trim = QPushButton("Cancel", host)
        tools = QWidget(host)
        tools.resize(120, 36)
        host.show()
        tools.show()
        app = SimpleNamespace(_trim_tools_placement="left")
        try:
            animate_footer_overlay_widget(tools, show=False)
            self.assertIsNotNone(getattr(tools, "_footer_overlay_anim", None))
            self.assertIs(getattr(tools, "_footer_overlay_anim_show", None), False)

            _apply_trim_tools_visibility(app, tools, trim, True)
            self.assertIs(getattr(tools, "_footer_overlay_anim_show", None), True)
            _ensure_footer_overlay_visible(tools)
            self.assertTrue(tools.isVisible())

            # Wait past the 200ms fade duration; pill must stay visible.
            from PySide6.QtTest import QTest

            QTest.qWait(260)
            self._flush()
            self.assertTrue(tools.isVisible())
            self.assertIsNone(getattr(tools, "_footer_overlay_anim", None))
        finally:
            host.close()

    def test_bottom_summary_steempeglogo_is_larger_than_vendor_logo(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.render_controller import RenderMixin

        lbl = ElidedLabel()
        lbl.setStyleSheet("color: #e0e0e0; font-size: 14px; font-weight: bold;")
        lbl.ensurePolished()
        lbl.resize(480, max(19, lbl.sizeHint().height()))
        lbl.show()
        host = SimpleNamespace(bottom_text_label=lbl, _bottom_summary_parts=None)
        try:
            RenderMixin._apply_bottom_summary(
                host,
                "Muse Dash  >>  Direct, 1440p60  •  22.0 Mbps  •  ",
                "steempeglogo",
                "H.265",
                full_text="Muse Dash  >>  Direct, 1440p60  •  22.0 Mbps  •  H.265",
            )
            steem_icon = lbl._inline_icon
            self.assertIsNotNone(steem_icon)
            steem_h = steem_icon.height() / max(1.0, float(steem_icon.devicePixelRatio()))
            lbl.grab()

            RenderMixin._apply_bottom_summary(
                host,
                "Muse Dash  >>  1440p, 60 FPS  •  22.0 Mbps  •  ",
                "amdlogo",
                "H.265",
                full_text="Muse Dash  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265",
            )
            amd_icon = lbl._inline_icon
            self.assertIsNotNone(amd_icon)
            amd_h = amd_icon.height() / max(1.0, float(amd_icon.devicePixelRatio()))
            lbl.grab()

            self.assertEqual(round(steem_h), 19)
            self.assertEqual(round(amd_h), 15)
            self.assertGreater(steem_h, amd_h)
        finally:
            lbl.close()


if __name__ == "__main__":
    unittest.main()
