"""Offscreen tests for WhatsNewDialog loading, loaded, and error states."""
from __future__ import annotations

import os
import unittest
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QPushButton

from steempeg.ui.release_communication import WhatsNewDialog
from steempeg.ui.updater_mixin import UpdaterMixin


class WhatsNewDialogStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make_dialog(self) -> WhatsNewDialog:
        dialog = WhatsNewDialog("61", "60", "https://example.com/changelog")
        self.addCleanup(dialog.deleteLater)
        return dialog

    def test_update_footer_with_and_without_backup(self) -> None:
        root = TemporaryDirectory()
        self.addCleanup(root.cleanup)
        path = os.path.join(root.name, "backup")
        os.mkdir(path)
        for folder in (None, "None", "missing", "backup"):
            with self.subTest(folder=folder):
                dialog = WhatsNewDialog("61", "60", "https://example.com/changelog")
                updater = Mock()
                updater._installed_release_dialog.return_value = dialog
                with (
                    patch.object(dialog, "exec", side_effect=dialog.show),
                    patch("steempeg.ui.updater_mixin.get_save_directory", return_value=root.name),
                    patch("steempeg.ui.updater_mixin.open_path_with_default_app") as open_folder,
                ):
                    UpdaterMixin.show_update_success(updater, "60", folder)
                    buttons = {b.text(): b for b in dialog.findChildren(QPushButton)}
                    names = ["Full changelog", "Continue"]
                    backup = ["Import from backup", "Open backup folder"]
                    if folder == "backup":
                        names[1:1] = backup
                    else:
                        self.assertTrue(set(backup).isdisjoint(buttons))
                    row = [buttons[name] for name in names]
                    self.assertTrue(all(b.isVisible() for b in row))
                    self.assertEqual(len({b.mapTo(dialog, b.rect().center()).y() for b in row}), 1)
                    for left, right in zip(row, row[1:]):
                        self.assertLess(left.geometry().right(), right.geometry().left())
                    if folder == "backup":
                        buttons["Open backup folder"].click()
                        open_folder.assert_called_once_with(path)
                        self.assertTrue(dialog.isVisible())
                        buttons["Import from backup"].click()
                        updater._import_user_data_from_backup_path.assert_called_once_with(path, folder)
                        self.assertFalse(dialog.isVisible())
                    else:
                        dialog.close()

    def test_loading_then_loaded_with_date(self) -> None:
        dialog = self._make_dialog()
        dialog.set_notes_loading("Loading release notes…", status="Loading…")
        self.assertFalse(dialog._release_date.isHidden())
        self.assertEqual(dialog._release_date.text(), "Loading…")
        self.assertEqual(dialog._notes.placeholderText(), "Loading release notes…")

        dialog.set_notes("## Highlights\n- Fixed bug", published_at="2026-12-01T10:00:00Z")
        self.assertFalse(dialog._release_date.isHidden())
        self.assertNotEqual(dialog._release_date.text(), "Loading…")
        self.assertIn("Highlights", dialog._notes.toPlainText())

    def test_loaded_without_date_hides_loading_status(self) -> None:
        dialog = self._make_dialog()
        dialog.set_notes_loading("Checking GitHub…", status="Checking GitHub…")
        self.assertFalse(dialog._release_date.isHidden())

        dialog.set_notes("Some notes", published_at="")
        self.assertTrue(dialog._release_date.isHidden())
        self.assertIn("Some notes", dialog._notes.toPlainText())

    def test_error_state_shows_unavailable_and_detail(self) -> None:
        dialog = self._make_dialog()
        dialog.set_notes_loading("Loading release notes…", status="Loading…")
        dialog.set_notes_error("Website: HTTP 503; GitHub: Request timed out")
        self.assertFalse(dialog._release_date.isHidden())
        self.assertEqual(dialog._release_date.text(), "Unavailable")
        self.assertIn("Website: HTTP 503; GitHub: Request timed out", dialog._notes.placeholderText())


if __name__ == "__main__":
    unittest.main()
