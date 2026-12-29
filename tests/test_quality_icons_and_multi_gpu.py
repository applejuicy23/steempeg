"""Unit and offscreen Qt tests for Quality Preset vector icons and Multi-GPU flyout."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QSize, Qt  # noqa: E402
from PySide6.QtGui import QIcon  # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox  # noqa: E402

from steempeg.core.hw_devices import (  # noqa: E402
    HardwareEncoderDevice,
    _build_windows_devices_from_names,
    _parse_nvidia_smi_output,
    encoder_family_for_codec,
    ffmpeg_encoder_device_args,
    resolve_device_for_encoder,
    short_gpu_display_name,
)
from steempeg.infra.paths import get_resource_path  # noqa: E402
from steempeg.ui.icon_assets import (  # noqa: E402
    dash_summary_preset_pixmap,
    quality_preset_combo_icon,
    resolution_badge_asset,
    resolution_badge_pixmap,
    resolution_badge_token,
)
from steempeg.ui.widgets.encoder_gpu_flyout import (  # noqa: E402
    EncoderDeviceFlyout,
    install_encoder_gpu_flyout,
)
from steempeg.ui.widgets.quality_preset_dual_popup import QualityPresetDualPopup  # noqa: E402


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class ResolutionBadgeIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def test_badge_token_ladder(self) -> None:
        expected = {
            0: "",
            144: "LQ",
            260: "LQ",
            360: "LQ",
            480: "SD",
            720: "HD",
            1080: "FHD",
            1440: "2K",
            1800: "3K",
            2160: "4K",
            2880: "5K",
            3384: "6K",
            3840: "7K",
            4320: "8K",
            4860: "9K",
            5760: "10K",
            6000: "★",
            8640: "★",
        }
        for height, token in expected.items():
            with self.subTest(height=height):
                self.assertEqual(resolution_badge_token(height), token)
                asset = resolution_badge_asset(height)
                if 144 <= height <= 5760:
                    self.assertTrue(asset.endswith("_quality.svg"))
                    self.assertTrue(os.path.isfile(get_resource_path(asset)), asset)
                else:
                    self.assertEqual(asset, "")

    def test_pixmaps_and_combo_icons_across_dprs(self) -> None:
        for dpr in (1.0, 1.25):
            for h in (144, 360, 480, 720, 1080, 1440, 1800, 2160, 2880, 3384, 3840, 4320, 4860, 5760, 6000):
                pix = resolution_badge_pixmap(h, 16, dpr=dpr)
                self.assertFalse(pix.isNull(), f"null pixmap for {h}p")
                lh = pix.height() / pix.devicePixelRatio()
                self.assertAlmostEqual(lh, 16.0, delta=0.8)

            two_k = resolution_badge_pixmap(1440, 16, dpr=dpr)
            hd = resolution_badge_pixmap(720, 16, dpr=dpr)
            fhd = resolution_badge_pixmap(1080, 16, dpr=dpr)
            two_k_lw = two_k.width() / two_k.devicePixelRatio()
            hd_lw = hd.width() / hd.devicePixelRatio()
            fhd_lw = fhd.width() / fhd.devicePixelRatio()
            self.assertAlmostEqual(two_k_lw, 16.0, delta=0.8)
            self.assertGreater(hd_lw, 16.0)
            self.assertGreater(fhd_lw, hd_lw)
            self.assertGreater(hd_lw, two_k_lw)

            # Verify handcrafted lq_quality.svg actually paints non-transparent pixels.
            lq_img = resolution_badge_pixmap(360, 16, dpr=dpr).toImage()
            has_opaque = any(
                lq_img.pixelColor(x, y).alpha() > 0
                for y in range(lq_img.height())
                for x in range(lq_img.width())
            )
            self.assertTrue(has_opaque)

            direct = quality_preset_combo_icon("Direct Copy (Lossless, 1440p)", dpr=dpr)
            self.assertFalse(direct.isNull())
            reenc = quality_preset_combo_icon(
                "Original (Re-encoded, 1440p)", is_reencode=True, dpr=dpr
            )
            self.assertFalse(reenc.isNull())
            std = quality_preset_combo_icon("1440p (Very good Quality)", height=1440, dpr=dpr)
            self.assertFalse(std.isNull())
            sel_pix = std.pixmap(QSize(16, 16), QIcon.Mode.Selected, QIcon.State.Off)
            self.assertFalse(sel_pix.isNull())
            target = quality_preset_combo_icon("🎯 Target File Size...", dpr=dpr)
            self.assertTrue(target.isNull())

            for valid_tail in (
                "Direct, 1440p60  •  22 Mbps  •  H.265",
                "Original, 1440p60  •  22 Mbps  •  H.265",
                "1440p, 60 FPS  •  22 Mbps  •  H.265",
                "1080p, 60 FPS  •  16 Mbps  •  H.264",
                "720p, 30 FPS  •  8 Mbps  •  H.264",
                "480p",
                "360p",
                "2160p",
            ):
                with self.subTest(dpr=dpr, tail=valid_tail):
                    p = dash_summary_preset_pixmap(valid_tail, 15, dpr=dpr)
                    self.assertFalse(p.isNull())

            for null_tail in ("AUDIO ONLY: AAC 192 kbps", "Target size  •  50 MB"):
                with self.subTest(dpr=dpr, tail=null_tail):
                    p = dash_summary_preset_pixmap(null_tail, 15, dpr=dpr)
                    self.assertTrue(p.isNull())

    def test_dual_popup_preserves_16x16_icons(self) -> None:
        combo = QComboBox()
        combo.setIconSize(QSize(16, 16))
        combo.addItem("Standard")
        combo.setItemData(0, {"kind": "header"}, Qt.ItemDataRole.UserRole)
        combo.addItem(
            quality_preset_combo_icon("1440p (Very good Quality)", height=1440),
            "1440p (Very good Quality)",
        )
        combo.setItemData(1, {"kind": "standard", "height": 1440}, Qt.ItemDataRole.UserRole)
        combo.setCurrentIndex(1)

        popup = QualityPresetDualPopup(combo)
        popup.rebuild()
        self.assertEqual(popup._left["list"].iconSize(), QSize(16, 16))
        self.assertEqual(popup._right["list"].iconSize(), QSize(16, 16))
        self.assertEqual(popup._left["list"].count(), 1)
        self.assertFalse(popup._left["list"].item(0).icon().isNull())
        popup.close()
        app = QApplication.instance()
        if app is not None:
            app.removeEventFilter(popup)
        combo.removeEventFilter(popup)
        combo.window().removeEventFilter(popup)
        popup.deleteLater()
        combo.deleteLater()


class MultiGpuDiscoveryAndArgsTests(unittest.TestCase):
    def test_family_classification_and_short_names(self) -> None:
        self.assertEqual(encoder_family_for_codec("h264_nvenc"), "nvenc")
        self.assertEqual(encoder_family_for_codec("hevc_amf"), "amf")
        self.assertEqual(encoder_family_for_codec("av1_qsv"), "qsv")
        self.assertEqual(encoder_family_for_codec("h264_vaapi"), "vaapi")
        self.assertEqual(encoder_family_for_codec("libx264"), "cpu")
        self.assertEqual(encoder_family_for_codec("__steempeg_direct_copy__"), "")

        self.assertEqual(short_gpu_display_name("NVIDIA GeForce RTX 5070 Ti"), "RTX 5070 Ti")
        self.assertEqual(short_gpu_display_name("AMD Radeon RX 580"), "RX 580")
        self.assertEqual(short_gpu_display_name("Intel(R) UHD Graphics 630"), "UHD Graphics 630")

    def test_windows_parsing_filters_virtual_and_parses_nvidia_smi(self) -> None:
        smi = _parse_nvidia_smi_output(
            "0, NVIDIA GeForce RTX 5070 Ti\n1, NVIDIA GeForce GTX 1660 SUPER\n"
        )
        self.assertEqual(len(smi), 2)
        self.assertEqual(smi[0].device_id, "0")
        self.assertEqual(smi[1].device_id, "1")

        parsed = _build_windows_devices_from_names(
            [
                "Microsoft Basic Display Driver",
                "Parsec Virtual Display Adapter",
                "NVIDIA GeForce RTX 5070 Ti",
                "AMD Radeon RX 580",
                "Intel(R) UHD Graphics 630",
                "Intel(R) Arc(TM) B580 Graphics",
            ],
            nvidia_smi_devices=smi,
        )
        self.assertEqual([d.name for d in parsed["nvenc"]], [
            "NVIDIA GeForce RTX 5070 Ti",
            "NVIDIA GeForce GTX 1660 SUPER",
        ])
        self.assertEqual([d.name for d in parsed["amf"]], ["AMD Radeon RX 580"])
        self.assertEqual(len(parsed["qsv"]), 2)
        self.assertEqual(resolve_device_for_encoder(parsed["nvenc"], "1").device_id, "1")
        self.assertEqual(resolve_device_for_encoder(parsed["nvenc"], "99").device_id, "0")

    def test_ffmpeg_device_args(self) -> None:
        self.assertEqual(
            ffmpeg_encoder_device_args("h264_nvenc", "1", platform_name="win32"),
            ("", "-gpu 1 ", ""),
        )
        self.assertEqual(
            ffmpeg_encoder_device_args("hevc_vaapi", "/dev/dri/renderD129", platform_name="linux"),
            ("", "", "/dev/dri/renderD129"),
        )
        pre, enc, node = ffmpeg_encoder_device_args(
            "hevc_qsv", "/dev/dri/renderD128", platform_name="linux"
        )
        self.assertIn('/dev/dri/renderD128', pre)
        self.assertEqual((enc, node), ("", ""))

        pre_w, _, _ = ffmpeg_encoder_device_args("h264_qsv", "1", platform_name="win32")
        self.assertIn("d3d11va=hw:1", pre_w)
        pre_a, _, _ = ffmpeg_encoder_device_args("h264_amf", "1", platform_name="win32")
        self.assertIn("d3d11va=amf:1", pre_a)
        self.assertEqual(ffmpeg_encoder_device_args("libx264", "cpu"), ("", "", ""))


class EncoderGpuFlyoutWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def test_flyout_gpu_selection_and_locked_cpu_row(self) -> None:
        gpus = [
            HardwareEncoderDevice("nvenc", "0", "NVIDIA GeForce RTX 5070 Ti"),
            HardwareEncoderDevice("nvenc", "1", "NVIDIA GeForce GTX 1660 SUPER"),
        ]
        cpu = [HardwareEncoderDevice("cpu", "cpu", "AMD Ryzen 7 9850X3D", locked=True)]
        picked: list[tuple[str, str, str]] = []

        flyout = EncoderDeviceFlyout()
        self.assertTrue(bool(flyout.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus))
        self.assertTrue(flyout.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        flyout.device_selected.connect(
            lambda codec, disp, dev: picked.append((codec, disp, dev.device_id))
        )
        rebuilt_first = flyout.set_devices(
            codec="h264_nvenc",
            display_name="NVENC (NVIDIA GPU)",
            devices=gpus,
            selected_id="0",
        )
        self.assertTrue(rebuilt_first)
        first_rows = list(flyout._rows)
        # Identical payload must reuse existing tile widgets without rebuilding.
        rebuilt_again = flyout.set_devices(
            codec="h264_nvenc",
            display_name="NVENC (NVIDIA GPU)",
            devices=gpus,
            selected_id="0",
        )
        self.assertFalse(rebuilt_again)
        self.assertEqual([id(r) for r in flyout._rows], [id(r) for r in first_rows])

        self.assertEqual(len(flyout._rows), 2)
        self.assertTrue(flyout._rows[0]._selected)
        self.assertFalse(flyout._rows[1]._selected)

        flyout.show_passive()
        QApplication.processEvents()
        row1_global = flyout._rows[1].mapToGlobal(flyout._rows[1].rect().center())
        flyout.set_hover_global_pos(row1_global)
        self.assertTrue(flyout._rows[1]._hovered)
        self.assertFalse(flyout._rows[0]._hovered)
        self.assertEqual(flyout.device_at_global_pos(row1_global), gpus[1])
        flyout.clear_hover()
        self.assertFalse(flyout._rows[1]._hovered)
        self.assertIsNone(flyout.device_at_global_pos(QPoint(-5000, -5000)))

        flyout._rows[1].click()
        self.assertEqual(picked, [("h264_nvenc", "NVENC (NVIDIA GPU)", "1")])

        flyout.set_devices(
            codec="libx264",
            display_name="CPU (Software)",
            devices=cpu,
            selected_id="",
        )
        self.assertEqual(len(flyout._rows), 1)
        self.assertFalse(flyout._rows[0].isEnabled())
        flyout._rows[0].click()
        self.assertEqual(len(picked), 1)
        flyout.close()
        flyout.deleteLater()

    def test_flyout_switch_devices_while_visible_keeps_full_size(self) -> None:
        gpus = [
            HardwareEncoderDevice("nvenc", "0", "NVIDIA GeForce RTX 5070 Ti"),
            HardwareEncoderDevice("nvenc", "1", "NVIDIA GeForce GTX 1660 SUPER"),
        ]
        cpu = [HardwareEncoderDevice("cpu", "cpu", "AMD Ryzen 7 9850X3D", locked=True)]

        flyout = EncoderDeviceFlyout()
        flyout.set_devices(
            codec="h264_nvenc",
            display_name="NVENC (NVIDIA GPU)",
            devices=gpus,
            selected_id="0",
        )
        flyout.show_passive()
        QApplication.processEvents()
        self.assertGreater(flyout.width(), 80)
        self.assertGreaterEqual(flyout.height(), 68)
        self.assertTrue(all(r.isVisible() for r in flyout._rows))

        flyout.set_devices(
            codec="libx264",
            display_name="CPU (Software)",
            devices=cpu,
            selected_id="",
        )
        QApplication.processEvents()
        self.assertGreater(flyout.width(), 80)
        self.assertGreaterEqual(flyout.height(), 38)
        self.assertTrue(all(r.isVisible() for r in flyout._rows))

        flyout.set_devices(
            codec="h264_nvenc",
            display_name="NVENC (NVIDIA GPU)",
            devices=gpus,
            selected_id="0",
        )
        QApplication.processEvents()
        self.assertGreater(flyout.width(), 80)
        self.assertGreaterEqual(flyout.height(), 68)
        self.assertTrue(all(r.isVisible() for r in flyout._rows))
        flyout.close()
        flyout.deleteLater()

    def test_flyout_controller_idempotent_install_and_hide(self) -> None:
        combo = QComboBox()
        combo.addItem("NVENC (NVIDIA GPU)", "h264_nvenc")
        combo.addItem("CPU (Software)", "libx264")
        c1 = install_encoder_gpu_flyout(
            combo,
            get_devices=lambda codec, _d: [],
            get_selected_id=lambda _c, _d: "",
            on_select=lambda _c, _d, _dev: None,
        )
        c2 = install_encoder_gpu_flyout(
            combo,
            get_devices=lambda codec, _d: [],
            get_selected_id=lambda _c, _d: "",
            on_select=lambda _c, _d, _dev: None,
        )
        self.assertIs(c1, c2)
        c1.hide_now()
        self.assertFalse(c1.flyout().isVisible())
        combo.deleteLater()


    def test_update_bitrate_options_refreshes_summary_for_direct_copy(self) -> None:
        from types import SimpleNamespace
        from steempeg.ui.render_controller import RenderMixin

        class _Host(RenderMixin):
            def __init__(self) -> None:
                self.summary_calls = 0
                self.ui = SimpleNamespace(
                    combo_quality=QComboBox(),
                    combo_bitrate=QComboBox(),
                    combo_fps=QComboBox(),
                    combo_codec=QComboBox(),
                    combo_encode_speed=QComboBox(),
                )
                self.ui.combo_quality.addItem("Direct Copy (Lossless, 1440p)")
                self.ui.combo_quality.setItemData(
                    0, {"kind": "standard", "name": "original"}, Qt.ItemDataRole.UserRole
                )
                self.ui.combo_fps.addItem("60 FPS (Original)")
                self.ui.combo_bitrate.addItem("High - 22 Mbps")

            def _sync_original_audio_controls(self) -> None:
                pass

            def _refresh_source_video_bitrate(self) -> float:
                return 22.0

            def _set_combo_encoder_direct_copy_mode(self, _active: bool) -> None:
                pass

            def _sync_custom_combo_overlays(self) -> None:
                pass

            def update_final_setup(self) -> None:
                self.summary_calls += 1

        host = _Host()
        host.update_bitrate_options()
        self.assertEqual(host.summary_calls, 1)
        self.assertIn("Original", host.ui.combo_bitrate.currentText())


if __name__ == "__main__":
    unittest.main()
