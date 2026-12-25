"""Regression tests for Render Settings typography, borders, Apply chrome, and encoder logos."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QStyleOptionViewItem

from steempeg.ui import ui_theme as ut
from steempeg.ui.icon_assets import encoder_combo_icon
from steempeg.ui.render_controller import RenderMixin
from steempeg.ui.render_job_builder import (
    DIRECT_COPY_ENCODER_DATA,
    DIRECT_COPY_ENCODER_LABEL,
    _real_encoder_from_combo,
)
from steempeg.ui.render_panel import (
    PresetSectionHeader,
    SourcePathsBox,
    SummaryLabel,
)
from steempeg.ui.widgets.combo_chrome import QualitySectionHeaderDelegate
from steempeg.ui.widgets.preset_apply_button import PresetApplyButton
from steempeg.ui.widgets.quality_preset_dual_popup import QualityPresetDualPopup


class _FakeRenderHost(RenderMixin):
    def __init__(self, combo_encoder: QComboBox, combo_quality: QComboBox | None = None) -> None:
        self.ui = SimpleNamespace(combo_encoder=combo_encoder)
        if combo_quality is not None:
            self.ui.combo_quality = combo_quality
        self._saved_real_encoder = None


class RenderSettingsUiPolishTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_source_caption_matches_field_label_size_and_path_rows_have_borders(self) -> None:
        box = SourcePathsBox()
        cap_qss = box._caption.styleSheet()
        self.assertIn("font-size: 13px", cap_qss)
        self.assertIn("font-weight: bold", cap_qss)

        for theme in (
            ut.UI_THEME_DEFAULT,
            ut.UI_THEME_TRUE_DARK,
            ut.UI_THEME_TRUE_DARK_OLED,
        ):
            with patch.object(ut, "_active", ut.palette_for(theme)):
                self.assertIn("border: 1px solid", ut.render_settings_source_row_stylesheet())
                self.assertIn("border: 1px solid", ut.render_settings_output_path_row_stylesheet())

    def test_preset_section_headers_and_combo_header_delegate_use_14px_bold(self) -> None:
        header = PresetSectionHeader("Standard")
        lbl = header.findChild(QLabel)
        self.assertIsNotNone(lbl)
        self.assertIn("font-size: 14px", lbl.styleSheet())
        self.assertIn("font-weight: bold", lbl.styleSheet())

        combo = QComboBox()
        combo.addItem("Standard", {"kind": "header"})
        delegate = QualitySectionHeaderDelegate(combo)
        opt = QStyleOptionViewItem()
        index = combo.model().index(0, 0)
        self.assertGreaterEqual(delegate.sizeHint(opt, index).height(), 24)

        img = QImage(200, 30, QImage.Format.Format_ARGB32_Premultiplied)
        img.fill(Qt.GlobalColor.transparent)
        painter = QPainter(img)
        seen_fonts = []
        orig_set_font = painter.setFont

        def _capture_font(f):
            seen_fonts.append(f)
            return orig_set_font(f)

        painter.setFont = _capture_font  # type: ignore[method-assign]
        delegate.paint(painter, opt, index)
        painter.end()
        self.assertTrue(any(f.pixelSize() == 14 and f.bold() for f in seen_fonts))

        dual = QualityPresetDualPopup(combo)
        for col in (dual._left, dual._right):
            col_hdr = col["host"].findChild(QLabel)
            self.assertIsNotNone(col_hdr)
            self.assertIn("font-size: 14px", col_hdr.styleSheet())
            self.assertIn("font-weight: bold", col_hdr.styleSheet())
            self.assertGreaterEqual(col_hdr.height(), 22)
        dual.deleteLater()

    def test_apply_buttons_match_save_as_and_menu_has_no_max_height_30(self) -> None:
        btn = PresetApplyButton()
        self.assertGreaterEqual(btn.minimumWidth(), 72)

        solo_qss = ut.presets_apply_solo_stylesheet()
        split_qss = ut.presets_apply_split_stylesheet()
        self.assertIn("font-size: 13px", solo_qss)
        self.assertIn("border: 2px solid", solo_qss)
        self.assertIn("font-size: 13px", split_qss)
        self.assertIn("border: 2px solid", split_qss)
        self.assertNotIn("max-height: 30px", split_qss)
        self.assertNotIn("min-height: 30px", split_qss)

    def test_encoder_combo_icon_returns_non_null_fixed_box_icons(self) -> None:
        for key in (
            "nvidialogo",
            "amdlogo",
            "intellogo",
            "vaapilogo",
            "cpulogo",
            "steempeglogo",
        ):
            icon = encoder_combo_icon(key, 16)
            self.assertFalse(icon.isNull(), f"Expected non-null icon for {key}")

        # Regression: at DPR=2.0 the glyph must stay centered, not shrunk into top-left.
        icon_hi = encoder_combo_icon("steempeglogo", 16, dpr=2.0)
        pm = icon_hi.pixmap(QSize(16, 16), 2.0)
        img = pm.toImage()
        self.assertEqual(img.width(), 32)
        self.assertEqual(img.height(), 32)
        has_bottom_right_pixel = any(
            img.pixelColor(x, y).alpha() > 0
            for x in range(16, img.width())
            for y in range(16, img.height())
        )
        self.assertTrue(
            has_bottom_right_pixel,
            "DPR=2.0 encoder_combo_icon glyph was shrunk into the top-left quadrant",
        )

    def test_direct_copy_encoder_placeholder_roundtrip(self) -> None:
        combo = QComboBox()
        combo.addItem(encoder_combo_icon("nvidialogo", 16), "NVENC (NVIDIA GPU)", "h264_nvenc")
        combo.addItem(encoder_combo_icon("amdlogo", 16), "AMF (AMD GPU)", "h264_amf")
        combo.addItem(encoder_combo_icon("cpulogo", 16), "CPU (Software)", "libx264")
        combo.setCurrentIndex(1)  # AMF

        host = _FakeRenderHost(combo)
        host._set_combo_encoder_direct_copy_mode(True)

        self.assertFalse(combo.isEnabled())
        self.assertEqual(combo.currentText(), DIRECT_COPY_ENCODER_LABEL)
        self.assertEqual(combo.currentData(Qt.UserRole), DIRECT_COPY_ENCODER_DATA)
        self.assertEqual(
            _real_encoder_from_combo(host.ui, host._saved_real_encoder),
            ("AMF (AMD GPU)", "h264_amf"),
        )

        host._set_combo_encoder_direct_copy_mode(False)
        self.assertTrue(combo.isEnabled())
        self.assertEqual(combo.count(), 3)
        self.assertEqual(combo.currentText(), "AMF (AMD GPU)")
        self.assertEqual(combo.currentData(Qt.UserRole), "h264_amf")

    def test_summary_label_renders_icon_and_steempeg_for_encoder(self) -> None:
        summary = SummaryLabel()
        summary.setText("Quality: Direct Copy\nEncoder: Steempeg\n")
        labels = [lbl.text() for lbl in summary.findChildren(QLabel)]
        self.assertIn("Steempeg", labels)
        pix_labels = [
            lbl for lbl in summary.findChildren(QLabel)
            if lbl.pixmap() is not None and not lbl.pixmap().isNull()
        ]
        self.assertGreaterEqual(len(pix_labels), 1)


if __name__ == "__main__":
    unittest.main()
