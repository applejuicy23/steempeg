"""Regression tests for the Linux libmpv numeric-locale startup path."""

from __future__ import annotations

import locale
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


class NumericLocaleTests(unittest.TestCase):
    def test_configure_numeric_locale_sets_environment_and_active_locale(self):
        from steempeg.infra.numeric_locale import configure_numeric_locale

        previous = os.environ.get("LC_NUMERIC")
        os.environ["LC_NUMERIC"] = "en_US.UTF-8"
        try:
            with patch.object(locale, "setlocale", return_value="C") as setlocale:
                self.assertTrue(configure_numeric_locale())
            self.assertEqual(os.environ["LC_NUMERIC"], "C")
            setlocale.assert_called_once_with(locale.LC_NUMERIC, "C")
        finally:
            if previous is None:
                os.environ.pop("LC_NUMERIC", None)
            else:
                os.environ["LC_NUMERIC"] = previous


class LinuxDesktopEntryTests(unittest.TestCase):
    def test_generated_desktop_entry_keeps_c_numeric_locale(self):
        from steempeg.infra.linux_desktop import install_linux_desktop_entry

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pack = tmp_path / "Steempeg-linux"
            pack.mkdir()
            (pack / "Steempeg-linux").write_text("#!/bin/sh\n", encoding="utf-8")
            icon = tmp_path / "logo.png"
            icon.write_bytes(b"png")
            home = tmp_path / "home"

            with (
                patch.object(sys, "platform", "linux"),
                patch("steempeg.infra.paths.get_install_root", return_value=str(pack)),
                patch("steempeg.infra.paths.get_resource_path", return_value=str(icon)),
                patch.object(Path, "home", return_value=home),
            ):
                install_linux_desktop_entry()

            desktop = home / ".local" / "share" / "applications" / "steempeg.desktop"
            text = desktop.read_text(encoding="utf-8")
            self.assertIn("Exec=env LC_NUMERIC=C", text)
            self.assertIn("Steempeg-linux", text)


if __name__ == "__main__":
    unittest.main()
