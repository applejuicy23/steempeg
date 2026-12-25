import ctypes
import fcntl
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from steempeg.infra import paths
from steempeg.ui import settings_prefs


class LinuxBtrfsNocowTests(unittest.TestCase):
    def setUp(self) -> None:
        paths._BTRFS_NOCOW_CACHE.clear()

    def tearDown(self) -> None:
        paths._BTRFS_NOCOW_CACHE.clear()

    def test_non_linux_returns_false_without_ioctl(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(paths.sys, "platform", "win32"),
                mock.patch.object(fcntl, "ioctl") as ioctl_mock,
            ):
                self.assertFalse(paths._is_linux_btrfs_path(tmp))
                with mock.patch.object(paths, "_is_linux_btrfs_path") as is_btrfs:
                    self.assertFalse(paths.ensure_linux_btrfs_nocow(tmp))
                    is_btrfs.assert_not_called()
                ioctl_mock.assert_not_called()

    def test_non_btrfs_returns_false_without_ioctl(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux-only test")
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(paths, "_is_linux_btrfs_path", return_value=False),
                mock.patch.object(fcntl, "ioctl") as ioctl_mock,
            ):
                self.assertFalse(paths.ensure_linux_btrfs_nocow(tmp))
                ioctl_mock.assert_not_called()

    def test_real_btrfs_sets_nocow_flag_idempotently(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux-only test")
        repo_dir = str(Path(__file__).resolve().parent.parent)
        if not paths._is_linux_btrfs_path(repo_dir):
            self.skipTest("Workspace is not on Btrfs")
        with tempfile.TemporaryDirectory(prefix=".nocow_test_", dir=repo_dir) as tmp:
            self.assertTrue(paths.ensure_linux_btrfs_nocow(tmp))
            long_size = ctypes.sizeof(ctypes.c_long)
            fs_ioc_getflags = (2 << 30) | (long_size << 16) | (0x66 << 8) | 1
            fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
            try:
                buf = bytearray(long_size)
                fcntl.ioctl(fd, fs_ioc_getflags, buf, True)
                flags = struct.unpack("L", buf)[0]
                self.assertTrue(bool(flags & paths._FS_NOCOW_FL))
            finally:
                os.close(fd)
            # Clear cache to verify the already-set path also succeeds cleanly.
            paths._BTRFS_NOCOW_CACHE.clear()
            self.assertTrue(paths.ensure_linux_btrfs_nocow(tmp))

    def test_ioctl_oserror_returns_false_cleanly(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("Linux-only test")
        with tempfile.TemporaryDirectory() as tmp:
            with (
                mock.patch.object(paths, "_is_linux_btrfs_path", return_value=True),
                mock.patch.object(fcntl, "ioctl", side_effect=OSError("not supported")),
            ):
                self.assertFalse(paths.ensure_linux_btrfs_nocow(tmp))

    def test_default_export_dir_invokes_nocow_helper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rendered = os.path.join(tmp, "rendered_videos")
            with (
                mock.patch.object(paths, "default_rendered_videos_dir", return_value=rendered),
                mock.patch.object(paths, "ensure_linux_btrfs_nocow", return_value=True) as nocow_mock,
            ):
                result = settings_prefs.default_export_dir()
            self.assertEqual(os.path.normpath(result), os.path.normpath(rendered))
            self.assertTrue(os.path.isdir(rendered))
            nocow_mock.assert_called_once_with(result)


if __name__ == "__main__":
    unittest.main()
