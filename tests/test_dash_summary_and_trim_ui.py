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
        self.assertEqual(encoder_vendor_logo_key("libx264", "CPU (Software)"), "cpulogo")
        self.assertEqual(encoder_vendor_logo_key("libx265", ""), "cpulogo")
        self.assertEqual(encoder_vendor_logo_key("libsvtav1", ""), "cpulogo")
        self.assertIsNone(encoder_vendor_logo_key("", ""))

        with patch(
            "steempeg.render.queue_display._detect_vaapi_vendor_logo_key",
            return_value="amdlogo",
        ):
            self.assertEqual(
                encoder_vendor_logo_key("hevc_vaapi", "VAAPI (Linux GPU)"),
                "amdlogo",
            )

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
        self.assertIsNone(vendor)
        self.assertEqual(prefix, full)
        self.assertEqual(suffix, "")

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
        for key in ("nvidialogo", "amdlogo", "intellogo", "cpulogo", "vaapilogo"):
            pix = encoder_vendor_pixmap(key, 16, dpr=2.0)
            self.assertFalse(pix.isNull(), key)
            self.assertGreaterEqual(pix.width(), 16)
            self.assertGreaterEqual(pix.height(), 16)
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
        lbl = ElidedLabel()
        lbl.resize(360, 24)
        lbl.show()
        icon = encoder_vendor_pixmap("nvidialogo", 16, dpr=2.0)
        lbl.set_rich_summary(
            "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  ",
            icon,
            "H.265",
            full_text="CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265",
        )
        self.assertEqual(lbl.text(), "CS2  >>  1440p, 60 FPS  •  22.0 Mbps  •  H.265")
        self.assertIsNotNone(lbl._inline_icon)
        lbl.grab()  # exercises rich paintEvent offscreen

        lbl.setText("Select a clip to continue...")
        self.assertIsNone(lbl._inline_icon)
        self.assertEqual(lbl.text(), "Select a clip to continue...")

    def test_trim_advanced_redesign_cards_badges_inline_delete_and_themes(self) -> None:
        canvas = TimelineCanvas()
        canvas.set_duration(30_000)
        dlg = TrimAdvancedDialog(canvas.trim_controller)
        try:
            dlg.show()
            self._flush()

            # Authentic 3-card layout.
            self.assertIsInstance(dlg.findChild(QFrame, "trimSegmentsCard"), QFrame)
            self.assertIsInstance(dlg.findChild(QFrame, "trimEditorCard"), QFrame)
            self.assertIsInstance(dlg.findChild(QFrame, "trimSequencePanel"), QFrame)

            # Exactly one ProBadge — on Sequence Rendering, NOT on TA title header.
            badges = dlg.findChildren(ProBadge)
            self.assertEqual(len(badges), 1)
            self.assertTrue(dlg._seq_frame.isAncestorOf(badges[0]))

            # Inline delete button removes the matching segment cleanly.
            canvas.trim_controller.add_segment(1_000, 5_000)
            canvas.trim_controller.add_segment(10_000, 15_000)
            self._flush()
            self.assertEqual(dlg._table.columnCount(), 5)
            self.assertEqual(dlg._lbl_segments_title.text(), "Segments (2)")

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


if __name__ == "__main__":
    unittest.main()
