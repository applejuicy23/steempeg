"""Regression tests for dead-code cleanup, bundled assets, and UI-thread perf guards."""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtWidgets import QApplication, QFrame, QLabel, QLineEdit, QPushButton, QWidget

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _app() -> QApplication:
    return QApplication.instance() or QApplication(sys.argv)


class DeadCodeAndAssetsTests(unittest.TestCase):
    def test_bundled_assets_include_quality_svgs_and_exist(self) -> None:
        from steempeg.infra.bundled_assets import BUNDLED_ASSET_FILES

        assets_dir = _REPO_ROOT / "assets"
        bundled = set(BUNDLED_ASSET_FILES)
        expected_svgs = (
            "lq_quality.svg",
            "sd_quality.svg",
            "hd_quality.svg",
            "fhd_quality.svg",
            "2k_quality.svg",
            "3k_quality.svg",
            "4k_quality.svg",
            "5k_quality.svg",
            "6k_quality.svg",
            "7k_quality.svg",
            "8k_quality.svg",
            "9k_quality.svg",
            "10k_quality.svg",
        )
        for name in expected_svgs:
            self.assertIn(name, bundled, f"Missing {name} in BUNDLED_ASSET_FILES")
            self.assertTrue((assets_dir / name).is_file(), f"Missing file assets/{name}")

        # Every entry in BUNDLED_ASSET_FILES must exist on disk.
        for name in BUNDLED_ASSET_FILES:
            self.assertTrue((assets_dir / name).is_file(), f"Missing bundled asset {name}")

        # Unused assets requested to be preserved must remain untouched.
        for kept in (
            "unknown_icon.ico",
            "rendering_square.png",
            "plus.png",
            "playinfo.png",
            "scroller.png",
        ):
            self.assertTrue((assets_dir / kept).is_file(), f"Should keep assets/{kept}")

    def test_dead_modules_removed_and_github_url_intact(self) -> None:
        removed = (
            "steempeg/pacher.py",
            "steempeg/ui/player/play_pause_pulse.py",
            "steempeg/ui/report_dialog.py",
            "_v38_controller_snip.txt",
            "steempeg/.cold_start_phased_archive.py",
            "steempeg/.cold_start_phased_notes.md",
            "steempeg/.footer_lane_experiment_archive.py",
            "steempeg/.footer_lane_experiment_notes.md",
            "steempeg/.footer_lane_experiment_archive.diff",
        )
        for rel in removed:
            self.assertFalse((_REPO_ROOT / rel).exists(), f"Expected removed: {rel}")

        from steempeg.infra.reports import GITHUB_ISSUES_URL

        self.assertTrue(GITHUB_ISSUES_URL.startswith("https://github.com/applejuicy23/steempeg"))

    def test_deduplicated_modules_import_without_cycles(self) -> None:
        import steempeg.core.dash.discovery as discovery
        import steempeg.core.dash.mpd as mpd
        import steempeg.library.rendered_scan as rendered_scan
        import steempeg.render.export_presets as export_presets
        import steempeg.render.queue_display as queue_display

        self.assertIs(discovery.parse_duration_seconds, mpd.parse_duration_seconds)
        self.assertIs(queue_display._short_codec, export_presets._short_codec)
        self.assertEqual(rendered_scan._format_file_size(2048), "2.0 KB")


class HotPathStylesheetTests(unittest.TestCase):
    def test_repeated_restyle_triggers_zero_redundant_set_stylesheet(self) -> None:
        _app()
        from PySide6.QtCore import QEvent

        from steempeg.ui.library.library_tab import LibraryTabWidget
        from steempeg.ui.library.rendered_filters import RenderedFilterMenu
        from steempeg.ui.library.screenshots_filters import ScreenshotsFilterMenu
        from steempeg.ui.render_panel import apply_render_panel_theme_chrome
        from steempeg.ui.ui_density import COMFORT

        tab = LibraryTabWidget("clips", "Clips", closable=True)
        tab.set_active(True)
        rendered_menu = RenderedFilterMenu()
        rendered_menu.apply_density(COMFORT)
        shots_menu = ScreenshotsFilterMenu()
        shots_menu.apply_density(COMFORT)

        panel_root = QWidget()
        stat = QFrame(panel_root)
        stat.setObjectName("settingsStatBlock")
        card = QFrame(panel_root)
        card.setObjectName("summaryCard")
        src_row = QFrame(panel_root)
        src_row.setObjectName("srcRow")
        src_edit = QLineEdit(src_row)
        target_lbl = QLabel(panel_root)
        preset_btn = QPushButton(panel_root)
        preset_btn.setObjectName("PresetApplySolo")
        panel_root.settings_tabs = panel_root
        panel_root.label_target_size = target_lbl
        apply_render_panel_theme_chrome(panel_root)

        calls = []
        orig = QWidget.setStyleSheet

        def spy(self_widget, qss):
            calls.append((type(self_widget).__name__, self_widget.objectName()))
            return orig(self_widget, qss)

        try:
            with patch.object(QWidget, "setStyleSheet", spy):
                tab.set_active(True)
                QApplication.sendEvent(tab, QEvent(QEvent.Type.Enter))
                # Second enter with same state triggers zero extra setStyleSheet calls
                calls.clear()
                QApplication.sendEvent(tab, QEvent(QEvent.Type.Enter))
                self.assertEqual(calls, [], f"Redundant tab hover QSS: {calls}")

                rendered_menu.apply_density(COMFORT)
                self.assertEqual(calls, [], f"Redundant RenderedFilterMenu QSS: {calls}")

                shots_menu.apply_density(COMFORT)
                self.assertEqual(calls, [], f"Redundant ScreenshotsFilterMenu QSS: {calls}")

                apply_render_panel_theme_chrome(panel_root)
                self.assertEqual(calls, [], f"Redundant render_panel QSS: {calls}")
        finally:
            tab.close()
            rendered_menu.close()
            shots_menu.close()
            panel_root.close()


class BackgroundRenderedWorkersTests(unittest.TestCase):
    def test_rendered_health_recheck_worker_off_ui_thread(self) -> None:
        _app()
        from steempeg.core.dash import health
        from steempeg.core.rendered_health import RenderedHealthAssessment
        from steempeg.ui.library.refresh_workers import RenderedHealthRecheckWorker

        assessments = {
            os.path.normpath("a.mp4"): RenderedHealthAssessment(
                health.ClipHealthReport(health.ClipHealth.HEALTHY, []),
                duration_stream_sec=12.0,
                duration_sec=12.0,
            ),
            os.path.normpath("b.mp4"): RenderedHealthAssessment(
                health.ClipHealthReport(health.ClipHealth.DEGRADED, ["mismatch"]),
                duration_stream_sec=5.0,
                duration_sec=10.0,
            ),
        }
        progress_events: list[tuple[int, int]] = []
        finished_payloads: list[dict] = []

        worker = RenderedHealthRecheckWorker(["a.mp4", "b.mp4"], cache_dir=None)
        worker.progress.connect(lambda d, t: progress_events.append((d, t)))
        worker.finished_recheck.connect(finished_payloads.append)

        with (
            patch(
                "steempeg.core.rendered_media.load_rendered_companion_meta",
                return_value={},
            ),
            patch(
                "steempeg.core.rendered_health.assess_rendered_health",
                side_effect=lambda p, **_kw: assessments[os.path.normpath(p)],
            ),
        ):
            worker.start()
            self.assertTrue(worker.wait(5000))
        QApplication.processEvents()

        self.assertEqual(progress_events, [(1, 2), (2, 2)])
        self.assertEqual(len(finished_payloads), 1)
        payload = finished_payloads[0]
        self.assertEqual(payload["total"], 2)
        self.assertEqual(payload["counts"][health.ClipHealth.HEALTHY.value], 1)
        self.assertEqual(payload["counts"][health.ClipHealth.DEGRADED.value], 1)

    def test_rendered_remux_worker_off_ui_thread(self) -> None:
        _app()
        from steempeg.core.dash import health
        from steempeg.core.rendered_health import RenderedHealthAssessment
        from steempeg.ui.library.refresh_workers import RenderedRemuxWorker

        fake_assessment = RenderedHealthAssessment(
            health.ClipHealthReport(health.ClipHealth.HEALTHY, []),
            duration_stream_sec=8.0,
            duration_sec=8.0,
        )

        # Case 1: remux fails
        fail_payloads: list[dict] = []
        w_fail = RenderedRemuxWorker("clip.mp4", "ffmpeg", cache_dir=None)
        w_fail.finished_remux.connect(fail_payloads.append)
        with patch("steempeg.core.rendered_health.remux_shortest", return_value=False):
            w_fail.start()
            self.assertTrue(w_fail.wait(5000))
        QApplication.processEvents()
        self.assertEqual(len(fail_payloads), 1)
        self.assertFalse(fail_payloads[0]["ok"])
        self.assertIsNone(fail_payloads[0]["assessment"])

        # Case 2: remux succeeds and marks companion cured
        ok_payloads: list[dict] = []
        w_ok = RenderedRemuxWorker("clip.mp4", "ffmpeg", cache_dir=None)
        w_ok.finished_remux.connect(ok_payloads.append)
        with (
            patch("steempeg.core.rendered_health.remux_shortest", return_value=True),
            patch(
                "steempeg.core.rendered_media.load_rendered_companion_meta",
                return_value={"expected_duration_sec": 8.0},
            ),
            patch(
                "steempeg.core.rendered_health.assess_rendered_health",
                return_value=fake_assessment,
            ) as mock_assess,
            patch(
                "steempeg.core.rendered_health.apply_assessment_to_companion"
            ) as mock_apply,
        ):
            w_ok.start()
            self.assertTrue(w_ok.wait(5000))
        QApplication.processEvents()
        self.assertEqual(len(ok_payloads), 1)
        self.assertTrue(ok_payloads[0]["ok"])
        self.assertIs(ok_payloads[0]["assessment"], fake_assessment)
        mock_assess.assert_called_once()
        mock_apply.assert_called_once_with(
            "clip.mp4", fake_assessment, cured=True, cache_dir=None
        )


if __name__ == "__main__":
    unittest.main()
