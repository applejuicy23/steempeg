"""Check the emoji fallback used by Linux and Steam Deck builds."""
import os
import sys
import unittest
from unittest.mock import patch


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux font setup")
class LinuxEmojiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_library_emoji_use_bundled_font(self):
        from PySide6.QtGui import QFontDatabase, QTextLayout

        from steempeg.infra.linux_desktop import _register_bundled_twemoji

        if not hasattr(QFontDatabase, "applicationEmojiFontFamilies"):
            self.skipTest("Qt 6.9+ emoji selection API required")
        previous = QFontDatabase.applicationEmojiFontFamilies()
        self.addCleanup(QFontDatabase.setApplicationEmojiFontFamilies, previous)
        QFontDatabase.setApplicationEmojiFontFamilies([])
        load_font = QFontDatabase.addApplicationFont

        def load_and_track(path):
            font_id = load_font(path)
            self.assertGreaterEqual(font_id, 0, path)
            self.addCleanup(QFontDatabase.removeApplicationFont, font_id)
            return font_id

        with patch.object(QFontDatabase, "addApplicationFont", load_and_track):
            _register_bundled_twemoji()
        self.assertEqual(QFontDatabase.applicationEmojiFontFamilies(), ["Twemoji"])

        for emoji in "📁📂🎬📸😀":
            with self.subTest(emoji=emoji):
                layout = QTextLayout(emoji, self.app.font())
                layout.beginLayout()
                layout.createLine().setLineWidth(200)
                layout.endLayout()
                runs = layout.glyphRuns()
                self.assertTrue(runs)
                for run in runs:
                    self.assertEqual(run.rawFont().familyName(), "Twemoji")
                    self.assertNotIn(0, run.glyphIndexes())
