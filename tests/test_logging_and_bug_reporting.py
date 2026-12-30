"""Tests for dual App+FFmpeg / MPV+PyAV logging, startup env banner, UI, and issue templates."""
from __future__ import annotations

import logging
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from steempeg.infra import client_info
from steempeg.infra import logging as app_logging
from steempeg.infra.reports import GITHUB_ISSUES_URL
from steempeg.ui.lifecycle import LifecycleMixin


def _close_all_logging_handlers() -> None:
    """Close root and media file handlers so Windows temp dirs can be removed."""
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        try:
            h.close()
        except OSError:
            pass
    media = app_logging.get_media_logger()
    for h in list(media.handlers):
        media.removeHandler(h)
        try:
            h.close()
        except OSError:
            pass


class TestDualLogging(unittest.TestCase):
    def setUp(self) -> None:
        self._prev_media_env = os.environ.get(app_logging.MEDIA_LOG_ENV_VAR)
        self._prev_root_level = logging.getLogger().level

    def tearDown(self) -> None:
        _close_all_logging_handlers()
        logging.getLogger().setLevel(self._prev_root_level)
        if self._prev_media_env is None:
            os.environ.pop(app_logging.MEDIA_LOG_ENV_VAR, None)
        else:
            os.environ[app_logging.MEDIA_LOG_ENV_VAR] = self._prev_media_env

    def test_setup_dual_logs_and_mpv_routing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_log = app_logging.setup_logging(tmp, "64", session_ts="20261229_010203", level="info")
            media_log = app_logging.setup_media_logging(
                tmp, "64", session_ts="20261229_010203", level="debug"
            )
            self.assertEqual(os.path.basename(app_log), "steempeg_20261229_010203.log")
            self.assertEqual(os.path.basename(media_log), "mpv_pyav_20261229_010203.log")
            self.assertEqual(os.environ.get(app_logging.MEDIA_LOG_ENV_VAR), media_log)
            self.assertEqual(app_logging.get_media_log_path(), media_log)

            handler = app_logging.make_mpv_log_handler("MPV")
            handler("warn", "vo/gpu", "line one\nline two\n\n")
            handler(None, None, "")  # must not raise on malformed input

            app_logging.append_subprocess_media_log(
                media_log,
                "PyAV/card-worker",
                "INFO",
                "Worker started (PyAV 14.0.0)\nsecond line",
            )

            _close_all_logging_handlers()

            app_text = Path(app_log).read_text(encoding="utf-8")
            media_text = Path(media_log).read_text(encoding="utf-8")

            self.assertIn("APP + FFMPEG", app_text)
            self.assertNotIn("line one", app_text)
            self.assertNotIn("PyAV/card-worker", app_text)

            self.assertIn("MEDIA ENGINE LOG (MPV + PyAV)", media_text)
            self.assertIn("[WARNING] [MPV/vo/gpu] line one", media_text)
            self.assertIn("[WARNING] [MPV/vo/gpu] line two", media_text)
            self.assertIn("[INFO] [PyAV/card-worker] Worker started (PyAV 14.0.0)", media_text)
            self.assertIn("[INFO] [PyAV/card-worker] second line", media_text)

    def test_startup_environment_written_to_both_logs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            app_log = app_logging.setup_logging(tmp, "64", session_ts="20261229_020304", level="info")
            media_log = app_logging.setup_media_logging(
                tmp, "64", session_ts="20261229_020304", level="info"
            )
            fake_lines = [
                "OS: Windows 11 (build 26100) [AMD64]",
                "CPU: Test CPU",
                "GPU: Test GPU",
                "RAM: 32.0 GB",
                "Display: 1920x1080 @ 1.00x",
                "Steempeg: v64 | Build: Source | Channel: windows | Shell: desktop",
                "Media: FFmpeg 7.0 | FFprobe 7.0 | PyAV 14.0 | MPV 0.39.0",
                "Runtime: Python 3.13 | PySide6 6.8 | Qt 6.8",
            ]
            with patch(
                "steempeg.infra.client_info.collect_startup_env_lines",
                return_value=fake_lines,
            ):
                app_logging.log_startup_environment(
                    mpv_version="0.39.0",
                    display_summary="1920x1080 @ 1.00x",
                    shell_mode="desktop",
                )
            _close_all_logging_handlers()

            for log_path in (app_log, media_log):
                content = Path(log_path).read_text(encoding="utf-8")
                self.assertIn("--- SYSTEM ENVIRONMENT ---", content)
                self.assertIn("OS: Windows 11 (build 26100) [AMD64]", content)
                self.assertIn("Media: FFmpeg 7.0 | FFprobe 7.0 | PyAV 14.0 | MPV 0.39.0", content)
                self.assertIn("--------------------------", content)

    def test_resolve_pyav_version_uses_metadata_without_importing_av(self) -> None:
        with (
            patch.object(sys, "platform", "win32"),
            patch("importlib.metadata.version", return_value="14.2.0") as mock_ver,
            patch.dict(sys.modules, {"av": None}),
        ):
            self.assertEqual(client_info._resolve_pyav_version(), "14.2.0")
            mock_ver.assert_called_once_with("av")

    def test_prune_and_clear_cover_legacy_and_new_prefixes(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            names = [
                "steempeg_1.log",
                "mpv_engine_1.log",
                "mpv_pyav_1.log",
                "steempeg_keep.log",
                "mpv_pyav_keep.log",
                "unrelated.log",
            ]
            paths = []
            for idx, name in enumerate(names):
                full = os.path.join(tmp, name)
                Path(full).write_text("x" * 10, encoding="utf-8")
                os.utime(full, (1000 + idx, 1000 + idx))
                paths.append(full)

            keep = (os.path.join(tmp, "steempeg_keep.log"), os.path.join(tmp, "mpv_pyav_keep.log"))
            pruned = app_logging.prune_old_logs(tmp, keep_paths=keep, max_files=2)
            self.assertEqual(pruned, 1)
            self.assertFalse(os.path.exists(os.path.join(tmp, "steempeg_1.log")))
            self.assertTrue(os.path.exists(os.path.join(tmp, "unrelated.log")))

            removed, freed = app_logging.clear_log_files(tmp, keep_paths=keep)
            self.assertEqual(removed, 2)
            self.assertEqual(freed, 20)
            self.assertFalse(os.path.exists(os.path.join(tmp, "mpv_engine_1.log")))
            self.assertFalse(os.path.exists(os.path.join(tmp, "mpv_pyav_1.log")))
            self.assertTrue(os.path.exists(keep[0]))
            self.assertTrue(os.path.exists(keep[1]))
            self.assertTrue(os.path.exists(os.path.join(tmp, "unrelated.log")))


class TestBugReportingUiAndTemplates(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def test_logs_menu_omits_report_bug_and_renames_media_log(self) -> None:
        class _Host(LifecycleMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.btn_logs = QPushButton("Logs", self.ui)

        host = _Host()
        try:
            host.setup_logs_menu()
            menu = host.ui.btn_logs.menu()
            self.assertIsNotNone(menu)
            labels = [act.text() for act in menu.actions() if not act.isSeparator()]
            self.assertTrue(any("App + FFmpeg logs" in t for t in labels), labels)
            self.assertTrue(any("MPV + PyAV log" in t for t in labels), labels)
            self.assertTrue(any("Open logs folder" in t for t in labels), labels)
            self.assertTrue(any("Clear old logs" in t for t in labels), labels)
            self.assertTrue(any("Clear cache" in t for t in labels), labels)
            self.assertFalse(any("report a bug" in t.lower() for t in labels), labels)
        finally:
            host.ui.close()

    def test_about_dialog_has_github_issues_button_and_no_report_button(self) -> None:
        class _AboutHost(LifecycleMixin):
            def __init__(self) -> None:
                self.ui = QWidget()
                self.ui.resize(1600, 960)

            def load_user_settings(self) -> dict:
                return {"steempeg_pro": False}

        host = _AboutHost()
        captured: dict[str, object] = {}

        def _fake_exec(dlg: QDialog) -> int:
            btn_issues = dlg.findChild(QPushButton, "AboutGithubIssuesBtn")
            btn_report = dlg.findChild(QPushButton, "AboutReportBtn")
            captured["issues_btn"] = btn_issues
            captured["report_btn"] = btn_report
            if btn_issues is not None:
                captured["text"] = btn_issues.text()
                captured["has_icon"] = not btn_issues.icon().isNull()
                btn_issues.click()
            return 0

        try:
            with (
                patch("webbrowser.open") as mock_open,
                patch.object(QDialog, "exec", _fake_exec),
            ):
                host.show_about_dialog()
            self.assertIsNotNone(captured.get("issues_btn"))
            self.assertIsNone(captured.get("report_btn"))
            self.assertIn("GitHub Issues", str(captured.get("text", "")))
            self.assertTrue(captured.get("has_icon"))
            mock_open.assert_called_once_with(GITHUB_ISSUES_URL)
            self.assertEqual(
                GITHUB_ISSUES_URL,
                "https://github.com/applejuicy23/steempeg/issues/new/choose",
            )
        finally:
            host.ui.close()

    def test_github_issue_templates_exist_and_are_valid(self) -> None:
        root = Path(__file__).resolve().parent.parent / ".github" / "ISSUE_TEMPLATE"
        expected = ("config.yml", "bug_report.yml", "feature_request.yml")
        for name in expected:
            path = root / name
            self.assertTrue(path.is_file(), f"Missing template: {path}")
            text = path.read_text(encoding="utf-8")
            self.assertTrue(text.strip(), f"Empty template: {path}")
            self.assertNotIn("\t", text, f"Unexpected tab indentation in {name}")

        bug_text = (root / "bug_report.yml").read_text(encoding="utf-8")
        about_copy_label = "About → ⓘ (Client Information) → Copy"
        self.assertIn(about_copy_label, bug_text)
        self.assertIn("SYSTEM ENVIRONMENT", bug_text)
        self.assertLess(
            bug_text.index(about_copy_label),
            bug_text.index("SYSTEM ENVIRONMENT"),
            "Client Information Copy instructions should appear before log fallback.",
        )

        # Ensure OS/distro is a free-text input rather than a hardcoded distro dropdown.
        os_section_start = bug_text.index("id: os")
        os_section = bug_text[max(0, os_section_start - 30) : os_section_start + 80]
        self.assertIn("type: input", os_section)
        self.assertNotIn("type: dropdown", os_section)

        for needle in (
            "steempeg_YYYYMMDD_HHMMSS.log",
            "mpv_pyav_YYYYMMDD_HHMMSS.log",
            "full `.log` files",
            "UI only",
            "id: build_type",
            "id: os",
            "id: system_info",
            "id: description",
            "id: steps",
            "id: logs",
            "id: media_and_screenshots",
            "id: troubleshooting",
            "id: advanced_context",
            "id: checklist",
        ):
            self.assertIn(needle, bug_text)

        feat_text = (root / "feature_request.yml").read_text(encoding="utf-8")
        for needle in (
            "id: category",
            "id: summary",
            "id: proposal",
            "id: workaround",
            "id: platforms",
            "id: references",
        ):
            self.assertIn(needle, feat_text)

        try:
            import yaml
        except ImportError:
            yaml = None
        if yaml is not None:
            for name in expected:
                data = yaml.safe_load((root / name).read_text(encoding="utf-8"))
                self.assertIsInstance(data, dict, name)
            bug_data = yaml.safe_load(bug_text)
            self.assertEqual(bug_data.get("labels"), ["bug"])
            self.assertIsInstance(bug_data.get("body"), list)
            feat_data = yaml.safe_load(feat_text)
            self.assertEqual(feat_data.get("labels"), ["enhancement"])
            self.assertIsInstance(feat_data.get("body"), list)


if __name__ == "__main__":
    unittest.main()
