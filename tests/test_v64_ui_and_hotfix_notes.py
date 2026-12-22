"""Tests for hotfix release-note fallback, splitter/hover coupling, and top chrome insets."""

from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from PySide6.QtWidgets import QApplication, QCheckBox, QWidget

from steempeg.services.release_notices import base_release_version, release_lookup_keys
from steempeg.ui import layout_defaults
from steempeg.ui.settings_dialog import SettingsDialog
from steempeg.ui.settings_prefs import (
    KEY_HIDE_SPLITTER_HANDLES,
    KEY_QUEUE_HOVER,
    load_queue_hover,
)
from steempeg.ui.updater_mixin import UpdaterMixin


class _DummyUpdater(UpdaterMixin):
    def __init__(self, parent=None):
        self.ui = parent


class HotfixReleaseNotesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_base_release_version_and_lookup_keys(self):
        self.assertEqual(base_release_version("63f"), "63")
        self.assertEqual(base_release_version("v74f"), "74")
        self.assertEqual(base_release_version("62.1f"), "62.1")
        self.assertEqual(base_release_version("63"), "63")
        self.assertEqual(base_release_version("not-a-version"), "")

        self.assertEqual(
            release_lookup_keys("63f"),
            ((63, 0, 0, "f"), (63, 0, 0, "")),
        )
        self.assertEqual(
            release_lookup_keys("v74f"),
            ((74, 0, 0, "f"), (74, 0, 0, "")),
        )
        self.assertEqual(
            release_lookup_keys("62.1f"),
            ((62, 1, 0, "f"), (62, 1, 0, "")),
        )
        self.assertEqual(release_lookup_keys("63"), ((63, 0, 0, ""),))
        self.assertEqual(release_lookup_keys("invalid"), ())

    def test_installed_release_dialog_uses_cached_base_release_for_hotfix(self):
        cached = SimpleNamespace(
            version_str="63",
            body="### v63 notes\n- Hotfix v63f included",
            published_at="2026-12-18T00:00:00Z",
            milestones=[SimpleNamespace(short_label="Instant Engine")],
        )
        host = _DummyUpdater()
        with (
            patch("steempeg.ui.updater_mixin.APP_VERSION_STR", "63f"),
            patch("steempeg.services.release_catalog.load_releases_cache", return_value=[cached]),
            patch("steempeg.ui.release_communication.request_release_json") as req,
        ):
            dlg = host._installed_release_dialog()
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(dlg._changelog_url.endswith("/releases/tag/v63"))
            self.assertIn("Hotfix v63f included", dlg._notes.toPlainText())
            self.assertEqual(dlg._subtitle.text(), "Instant Engine")
            # Slogan lookup runs on manual open (previous=None)
            self.assertEqual(req.call_count, 1)

    def test_installed_release_dialog_falls_back_from_v63f_to_v63_on_github(self):
        calls = []

        def fake_request(_dialog, url, on_success, *, limit=0, on_error=None):
            calls.append(url)
            if url.endswith("/changelog/index.json"):
                on_success({"versions": [{"version": "63", "major": "Instant Engine"}]})
            elif url.endswith("/changelog/releases.json"):
                on_success({"releases": []})
            elif url.endswith("/tags/v63f"):
                on_error("HTTP 404")
            elif url.endswith("/tags/v63"):
                on_success(
                    {
                        "tag_name": "v63",
                        "draft": False,
                        "body": "Notes for v63 and v63f",
                        "published_at": "2026-12-18T00:00:00Z",
                    }
                )

        host = _DummyUpdater()
        with (
            patch("steempeg.ui.updater_mixin.APP_VERSION_STR", "63f"),
            patch("steempeg.services.release_catalog.load_releases_cache", return_value=[]),
            patch("steempeg.ui.release_communication.request_release_json", side_effect=fake_request),
        ):
            dlg = host._installed_release_dialog()
            self.addCleanup(dlg.deleteLater)
            self.assertTrue(any(u.endswith("/tags/v63f") for u in calls))
            self.assertTrue(any(u.endswith("/tags/v63") for u in calls))
            self.assertIn("Notes for v63 and v63f", dlg._notes.toPlainText())
            self.assertTrue(dlg._changelog_url.endswith("/releases/tag/v63"))


class SplitterHoverCouplingAndInsetsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_load_queue_hover_forces_true_when_handles_hidden(self):
        self.assertTrue(
            load_queue_hover({KEY_HIDE_SPLITTER_HANDLES: True, KEY_QUEUE_HOVER: False})
        )
        self.assertFalse(
            load_queue_hover({KEY_HIDE_SPLITTER_HANDLES: False, KEY_QUEUE_HOVER: False})
        )
        self.assertTrue(
            load_queue_hover({KEY_HIDE_SPLITTER_HANDLES: False, KEY_QUEUE_HOVER: True})
        )

    def test_sync_queue_hover_lock_for_splitters(self):
        fake = SimpleNamespace(
            _app=SimpleNamespace(_portable_shell=False),
            _chk_hide_splitter_handles=QCheckBox(),
            _chk_queue_hover=QCheckBox(),
            _refit_pane_percent_spins=MagicMock(),
        )
        fake._chk_queue_hover.setChecked(False)
        fake._chk_hide_splitter_handles.setChecked(True)
        SettingsDialog._sync_queue_hover_lock_for_splitters(fake)
        self.assertTrue(fake._chk_queue_hover.isChecked())
        self.assertFalse(fake._chk_queue_hover.isEnabled())
        self.assertTrue(fake._chk_queue_hover.toolTip())
        fake._refit_pane_percent_spins.assert_called_once_with()

        fake._chk_hide_splitter_handles.setChecked(False)
        SettingsDialog._sync_queue_hover_lock_for_splitters(fake)
        self.assertTrue(fake._chk_queue_hover.isEnabled())
        self.assertEqual(fake._chk_queue_hover.toolTip(), "")

    def test_top_chrome_insets_match_9_plus_2_split(self):
        from PySide6.QtWidgets import QHBoxLayout, QSplitter

        from steempeg.ui.window_chrome import install_title_bar

        self.assertEqual(layout_defaults.RIGHT_PANEL_PLAYER_TOP_INSET, 2)
        win = QWidget()
        self.addCleanup(win.close)
        win.horizontalLayout_main = QHBoxLayout(win)
        win.main_splitter = QSplitter(win)
        win.horizontalLayout_main.addWidget(win.main_splitter)
        install_title_bar(win)
        self.assertEqual(win._custom_content_margins, (9, 9, 9, 9))
        margins = win._custom_content_wrap.layout().contentsMargins()
        self.assertEqual(
            (margins.left(), margins.top(), margins.right(), margins.bottom()),
            (9, 9, 9, 9),
        )


if __name__ == "__main__":
    unittest.main()
