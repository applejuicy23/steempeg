"""Offscreen tests for WhatsNewDialog loading, loaded, and error states."""
from __future__ import annotations

import os
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from steempeg.ui.release_communication import WhatsNewDialog


class WhatsNewDialogStateTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make_dialog(self) -> WhatsNewDialog:
        dialog = WhatsNewDialog("61", "60", "https://example.com/changelog")
        self.addCleanup(dialog.deleteLater)
        return dialog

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
