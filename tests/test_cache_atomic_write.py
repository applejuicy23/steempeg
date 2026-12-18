"""Unit tests for platform-aware fsync in write_text_atomic."""
from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from steempeg.infra import cache


class WriteTextAtomicTests(unittest.TestCase):
    """Verify atomic text writes and platform-specific fsync defaults."""

    def test_skips_fsync_on_linux_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "queue.json"
            with mock.patch.object(cache.sys, "platform", "linux"), mock.patch.object(
                cache.os, "fsync", wraps=os.fsync
            ) as fsync_mock:
                cache.write_text_atomic(target, "[]")

            fsync_mock.assert_not_called()
            self.assertEqual(target.read_text(encoding="utf-8"), "[]")

    def test_calls_fsync_on_win32_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            target = Path(tmpdir) / "queue.json"
            with mock.patch.object(cache.sys, "platform", "win32"), mock.patch.object(
                cache.os, "fsync", wraps=os.fsync
            ) as fsync_mock:
                cache.write_text_atomic(target, '{"ok": true}')

            fsync_mock.assert_called_once()
            self.assertEqual(target.read_text(encoding="utf-8"), '{"ok": true}')

    def test_explicit_fsync_overrides_platform_default(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            linux_target = Path(tmpdir) / "forced_true.txt"
            win_target = Path(tmpdir) / "forced_false.txt"

            with mock.patch.object(cache.sys, "platform", "linux"), mock.patch.object(
                cache.os, "fsync", wraps=os.fsync
            ) as fsync_mock:
                cache.write_text_atomic(linux_target, "on", fsync=True)
            fsync_mock.assert_called_once()
            self.assertEqual(linux_target.read_text(encoding="utf-8"), "on")

            with mock.patch.object(cache.sys, "platform", "win32"), mock.patch.object(
                cache.os, "fsync", wraps=os.fsync
            ) as fsync_mock:
                cache.write_text_atomic(win_target, "off", fsync=False)
            fsync_mock.assert_not_called()
            self.assertEqual(win_target.read_text(encoding="utf-8"), "off")


if __name__ == "__main__":
    unittest.main()
