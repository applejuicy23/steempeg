import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QCheckBox, QComboBox, QLabel

from steempeg.render.output_formats import is_original_video_export
from steempeg.render.quality_presets import original_reencode_label, resolve_quality_for_source
from steempeg.ui.render_controller import RenderMixin
from steempeg.ui.render_thread import RenderThread


BIN = Path(__file__).resolve().parents[1] / "bin"
FFMPEG = BIN / ("ffmpeg.exe" if sys.platform == "win32" else "ffmpeg")
FFPROBE = BIN / ("ffprobe.exe" if sys.platform == "win32" else "ffprobe")


class OriginalReencodeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_legacy_original_and_new_original_are_distinct(self):
        fps = "60 FPS (Original)"
        for copy in ("Original", "Original (Lossless, 1440p)", "Direct Copy (Lossless, 1440p)"):
            self.assertTrue(is_original_video_export(copy, fps, False))
        self.assertFalse(is_original_video_export(original_reencode_label(1440), fps, False))
        self.assertEqual(
            resolve_quality_for_source(original_reencode_label(1440), 1000),
            original_reencode_label(1000),
        )

    def test_switch_changes_only_the_source_row_and_uses_the_rocket_for_copy(self):
        class Host(RenderMixin):
            current_orig_height = 1440

            def _mark_output_preset_custom(self):
                pass

        host = Host()
        combo = QComboBox()
        combo.addItem("Direct Copy", {"kind": "standard", "name": "original"})
        combo.addItem("720p (Mid Quality)", {"kind": "standard", "name": "720p"})
        toggle = QCheckBox()
        smart = QCheckBox()
        host.ui = SimpleNamespace(
            combo_quality=combo, check_reencode=toggle, label_reencode=QLabel(),
            check_smart_renderer=smart,
        )
        combo.currentTextChanged.connect(host._sync_reencode_toggle)
        toggle.toggled.connect(host.on_reencode_toggled)
        host._set_source_quality_row(0, False, 1440)
        self.assertFalse(combo.itemIcon(0).isNull())
        self.assertFalse(toggle.isChecked())
        self.assertTrue(smart.isEnabled())

        toggle.click()
        self.assertEqual(combo.currentText(), original_reencode_label(1440))
        self.assertTrue(combo.itemIcon(0).isNull())
        self.assertFalse(smart.isEnabled())
        combo.setCurrentIndex(1)
        self.assertTrue(toggle.isChecked())
        self.assertFalse(toggle.isEnabled())
        combo.setCurrentIndex(0)
        self.assertTrue(toggle.isChecked())
        self.assertTrue(toggle.isEnabled())
        host.select_source_quality("Original (Lossless, 1080p)")
        self.assertIn("Direct Copy", combo.currentText())
        self.assertFalse(toggle.isChecked())
        self.assertFalse(combo.itemIcon(0).isNull())

    @unittest.skipUnless(FFMPEG.is_file() and FFPROBE.is_file(), "bundled FFmpeg is unavailable")
    def test_video_is_reencoded_at_source_size_with_zero_one_or_two_trims(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.mp4"
            subprocess.run([
                str(FFMPEG), "-v", "error", "-f", "lavfi", "-i",
                "testsrc2=size=176x100:rate=20", "-t", "3", "-c:v", "mpeg4", str(source),
            ], check=True, capture_output=True, timeout=20)

            for ranges in ([], [(0.4, 1.2)], [(0.4, 1.2), (1.7, 2.5)]):
                with self.subTest(ranges=ranges):
                    output = Path(folder) / f"output-{len(ranges)}.mp4"
                    start, end = ranges[0] if len(ranges) == 1 else (-1.0, -2.0)
                    worker = RenderThread(
                        [str(source)], original_reencode_label(100), str(output), str(FFMPEG),
                        folder, "libx264", "900k", "20 FPS (Original)", False, True, "Copy", "192k",
                        trim_start_sec=start, trim_duration_sec=end - start, trim_ranges=ranges,
                    )
                    result = []
                    worker.finished_signal.connect(lambda ok, error, path: result.append((ok, error)))
                    worker.run()
                    self.assertEqual(result, [(True, "")])
                    probe = subprocess.run([
                        str(FFPROBE), "-v", "error", "-select_streams", "v:0",
                        "-show_entries", "stream=codec_name,width,height,duration",
                        "-of", "json", str(output),
                    ], check=True, capture_output=True, timeout=20)
                    video = json.loads(probe.stdout)["streams"][0]
                    self.assertEqual(video["codec_name"], "h264")
                    self.assertEqual((video["width"], video["height"]), (176, 100))
                    duration = sum(end - start for start, end in ranges) if ranges else 3.0
                    self.assertAlmostEqual(float(video["duration"]), duration, delta=0.06)
