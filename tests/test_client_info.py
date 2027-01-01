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
            self.assertGreaterEqual(dlg.width(), 1000)
            self.assertGreaterEqual(dlg.height(), 660)
        finally:
            dlg.close()
            dlg.deleteLater()

    def test_client_info_and_nested_about_center_on_outer_host(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QDialog, QWidget

        from steempeg.ui.client_info_dialog import ClientInfoDialog
        from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

        host = QWidget(None, Qt.WindowType.Window | Qt.WindowType.FramelessWindowHint)
        host.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        host.setGeometry(20, 20, 760, 740)
        host.show()

        nested_about = QDialog(host)
        nested_about.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        nested_about.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        nested_about.setFixedSize(426, 491)
        center_dialog_on_host(nested_about, host)
        nested_about.show()

        # Deliberately test both a nested dialog centered via center_dialog_on_host
        # and ClientInfoDialog opened from a shifted nested About parent.
        nested_about.move(40, 30)
        child_modal = QDialog(nested_about)
        child_modal.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        child_modal.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        child_modal.setFixedSize(360, 260)
        center_dialog_on_host(child_modal)
        child_modal.show()

        dlg = ClientInfoDialog(
            parent=nested_about,
            collector=lambda: [("System", [("OS", "TestOS")])],
            run_async=False,
        )
        dlg.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        dlg.show()
        try:
            host_geo = host.geometry()
            child_geo = child_modal.geometry()
            self.assertLessEqual(
                abs((child_geo.left() - host_geo.left()) - (host_geo.right() - child_geo.right())),
                1,
            )
            self.assertLessEqual(
                abs((child_geo.top() - host_geo.top()) - (host_geo.bottom() - child_geo.bottom())),
                1,
            )

            self.assertTrue(getattr(dlg, "_live_scale_keep_centered", False))
            dlg_geo = dlg.geometry()
            self.assertEqual(dlg.y(), 20 + (740 - dlg.height()) // 2)
            self.assertLessEqual(
                abs((dlg_geo.top() - host_geo.top()) - (host_geo.bottom() - dlg_geo.bottom())),
                1,
            )
        finally:
            dlg.close()
            dlg.deleteLater()
            child_modal.close()
            child_modal.deleteLater()
            nested_about.close()
            nested_about.deleteLater()
            host.close()
            host.deleteLater()

    def test_resolve_pyside_version_falls_back_when_top_level_version_is_none(self) -> None:
        from types import SimpleNamespace

        from steempeg.infra.client_info import _resolve_pyside_version

        self.assertEqual(
            _resolve_pyside_version(
                SimpleNamespace(__version__=None),
                SimpleNamespace(__version__="6.12.1"),
            ),
            "6.12.1",
        )

    def test_collect_client_info_reports_real_pyside_and_linux_channel(self) -> None:
        from steempeg.infra.client_info import _static_sections, collect_client_info
        from steempeg.services.release_catalog import update_channel

        _static_sections.cache_clear()
        sections = dict(collect_client_info())
        runtime = dict(sections["Runtime"])
        app = dict(sections["Steempeg"])
        self.assertNotEqual(runtime["PySide6"], "Unknown")
        self.assertNotEqual(runtime["PySide6"], "Not found")
        self.assertEqual(app["Update channel"], update_channel())

    def test_detect_linux_session_variants(self) -> None:
        from steempeg.infra.client_info import detect_linux_session

        self.assertEqual(
            detect_linux_session(
                platform="linux",
                env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"},
            ),
            "Wayland (KDE)",
        )
        self.assertEqual(
            detect_linux_session(
                platform="linux",
                env={"DISPLAY": ":0"},
            ),
            "X11",
        )
        self.assertEqual(
            detect_linux_session(
                platform="win32",
                env={"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"},
            ),
            "",
        )

    def test_collect_client_info_includes_display_and_linux_session(self) -> None:
        from unittest.mock import patch

        from steempeg.infra.client_info import collect_client_info

        with patch("steempeg.infra.client_info.detect_linux_session", return_value="Wayland (KDE)"):
            sections = dict(collect_client_info(display_summary="2560x1440 @ 1.25x"))
        system = dict(sections["System"])
        self.assertEqual(system["Display"], "2560x1440 @ 1.25x")
        self.assertEqual(system["Session"], "Wayland (KDE)")

    def test_format_display_summary_shows_actual_and_qt_live(self) -> None:
        from steempeg.infra.client_info import format_display_summary

        self.assertEqual(
            format_display_summary(
                logical_width=1969,
                logical_height=1108,
                dpr=1.30,
                qt_live_percent=130,
            ),
            "2560x1440 (Actual) / 1969x1108 @ 1.30x (Qt Live 130%)",
        )
        self.assertEqual(
            format_display_summary(
                logical_width=2048,
                logical_height=1152,
                dpr=1.25,
                qt_live_percent=None,
            ),
            "2560x1440 (Actual) / 2048x1152 @ 1.25x",
        )
        self.assertEqual(
            format_display_summary(
                logical_width=2560,
                logical_height=1440,
                dpr=1.00,
                qt_live_percent=100,
            ),
            "2560x1440 @ 1.00x (Qt Live 100%)",
        )
        self.assertEqual(
            format_display_summary(
                logical_width=2560,
                logical_height=1440,
                dpr=1.00,
                qt_live_percent=None,
                qt_scale_factor="1.25",
            ),
            "2560x1440 @ 1.00x (QT_SCALE_FACTOR=1.25)",
        )


if __name__ == "__main__":
    unittest.main()
