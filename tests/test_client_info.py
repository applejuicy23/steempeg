"""Offscreen tests for client platform detection, Bazzite SVG loading, and ClientInfoDialog."""
from __future__ import annotations

import os
import unittest


class ClientInfoTests(unittest.TestCase):
    """Verify platform badge resolution, SVG rasterization, and Client Information dialog."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    def test_parse_os_release_strips_quotes_and_comments(self) -> None:
        from steempeg.infra.client_info import parse_os_release

        raw = (
            "# OS metadata\n"
            "\n"
            "NAME=\"Bazzite\"\n"
            "ID='bazzite'\n"
            "PRETTY_NAME=\"Bazzite 41 (FROM Fedora Kinoite)\"\n"
            "VARIANT_ID=\"deck\"\n"
        )
        parsed = parse_os_release(raw)
        self.assertEqual(parsed["NAME"], "Bazzite")
        self.assertEqual(parsed["ID"], "bazzite")
        self.assertEqual(parsed["PRETTY_NAME"], "Bazzite 41 (FROM Fedora Kinoite)")
        self.assertEqual(parsed["VARIANT_ID"], "deck")

    def test_detect_client_platform_variants(self) -> None:
        from steempeg.infra.client_info import detect_client_platform

        w11 = detect_client_platform(platform="win32", windows_build=22631)
        self.assertEqual(
            (w11.kind, w11.label, w11.icon_asset),
            ("windows", "Windows 11", "windows.png"),
        )

        w10 = detect_client_platform(platform="win32", windows_build=19045)
        self.assertEqual(
            (w10.kind, w10.label, w10.icon_asset),
            ("windows", "Windows 10", "windows.png"),
        )

        bazzite = detect_client_platform(
            platform="linux",
            os_release={"ID": "bazzite", "NAME": "Bazzite"},
            steamdeck=True,
        )
        self.assertEqual(
            (bazzite.kind, bazzite.label, bazzite.icon_asset),
            ("bazzite", "Bazzite", "bazzitelogo.svg"),
        )

        steamos = detect_client_platform(
            platform="linux",
            os_release={"ID": "steamos", "NAME": "SteamOS"},
            steamdeck=False,
        )
        self.assertEqual(
            (steamos.kind, steamos.label, steamos.icon_asset),
            ("steamdeck", "Steam Deck (SteamOS)", "steamdeck.png"),
        )

        ubuntu = detect_client_platform(
            platform="linux",
            os_release={"ID": "ubuntu", "NAME": "Ubuntu"},
            steamdeck=False,
        )
        self.assertEqual(
            (ubuntu.kind, ubuntu.label, ubuntu.icon_asset),
            ("linux", "Linux (Ubuntu)", "linux.png"),
        )

        fedora = detect_client_platform(
            platform="linux",
            os_release={"ID": "fedora", "NAME": "Fedora Linux"},
            steamdeck=False,
        )
        self.assertEqual(
            (fedora.kind, fedora.label, fedora.icon_asset),
            ("linux", "Linux (Fedora)", "linux.png"),
        )

    def test_format_client_info_text_includes_sections_and_edgecut(self) -> None:
        from steempeg.infra.client_info import format_client_info_text

        text = format_client_info_text([
            ("System", [("OS", "Windows 11")]),
            ("Media engine", [("edgecut", "0.2.0 (Modified)")]),
        ])
        self.assertIn("System", text)
        self.assertIn("Media engine", text)
        self.assertIn("edgecut", text)
        self.assertIn("0.2.0 (Modified)", text)

    def test_load_pixmap_renders_bazzite_svg(self) -> None:
        from steempeg.ui.icon_assets import load_pixmap

        pix = load_pixmap("bazzitelogo.svg", 14)
        self.assertFalse(pix.isNull())
        self.assertGreater(pix.width(), 0)
        self.assertGreater(pix.height(), 0)

    def test_client_info_dialog_populates_text_and_enables_copy(self) -> None:
        from steempeg.ui.client_info_dialog import ClientInfoDialog

        dlg = ClientInfoDialog(
            collector=lambda: [("System", [("OS", "TestOS")])],
            run_async=False,
        )
        try:
            self.assertIn("TestOS", dlg._text_edit.toPlainText())
            self.assertTrue(dlg._btn_copy.isEnabled())
        finally:
            dlg.close()
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
