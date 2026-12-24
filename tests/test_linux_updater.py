"""Unit tests for Linux updater relaunch, permissions, folder guards, and bash install script."""
from __future__ import annotations

import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from steempeg import update_handler
from steempeg.services import update_install


class LinuxUpdaterTests(unittest.TestCase):
    def test_relaunch_main_linux_portable_uses_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe_dir = Path(tmp)
            launcher = exe_dir / "Steempeg-linux"
            launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            launcher.chmod(0o755)

            with (
                mock.patch.object(update_handler.sys, "platform", "linux"),
                mock.patch.object(update_handler.subprocess, "Popen") as popen,
            ):
                update_handler._relaunch_main(str(exe_dir))

            popen.assert_called_once()
            cmd = popen.call_args.args[0]
            self.assertEqual(cmd, [str(launcher)])
            self.assertTrue(popen.call_args.kwargs.get("start_new_session"))

    def test_relaunch_main_non_frozen_fallback_passes_module(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            py_exe = Path(tmp) / "python3.14"
            py_exe.write_text("", encoding="utf-8")
            with (
                mock.patch.object(update_handler.sys, "platform", "linux"),
                mock.patch("steempeg.infra.paths.is_frozen_build", return_value=False),
                mock.patch("steempeg.infra.paths.running_executable", return_value=str(py_exe)),
                mock.patch.object(update_handler.subprocess, "Popen") as popen,
            ):
                update_handler._relaunch_main(tmp)

            self.assertEqual(popen.call_args.args[0], [str(py_exe), "-m", "steempeg"])

    def test_relaunch_main_windows_frozen_uses_exe_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp) / "Steempeg.exe"
            exe.write_bytes(b"mz")
            with (
                mock.patch.object(update_handler.sys, "platform", "win32"),
                mock.patch("steempeg.infra.paths.is_frozen_build", return_value=True),
                mock.patch("steempeg.infra.paths.running_executable", return_value=str(exe)),
                mock.patch.object(update_handler.subprocess, "Popen") as popen,
            ):
                update_handler._relaunch_main(tmp)

            self.assertEqual(popen.call_args.args[0], [str(exe)])

    def test_ensure_portable_executables_marks_python_bin(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            targets = [
                root / "Steempeg-linux",
                root / "bin" / "ffmpeg",
                root / "python" / "bin" / "python3.14",
                root / "venv" / "bin" / "python",
            ]
            for path in targets:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("#!/bin/sh\n", encoding="utf-8")
                path.chmod(0o644)

            with mock.patch.object(update_install.sys, "platform", "linux"):
                update_install.ensure_portable_executables(str(root))

            for path in targets:
                mode = path.stat().st_mode
                self.assertTrue(mode & stat.S_IXUSR, f"missing +x on {path}")

    def test_deferred_install_sh_dry_run_renamed_folder_and_broken_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            install_dir = base / "Steempeg_v63f"
            extract_root = install_dir / "_update_extracted"
            source_dir = extract_root / "Steempeg-linux"

            # Existing install with user data, version.py, old launcher, and broken symlink.
            (install_dir / "steempeg").mkdir(parents=True)
            (install_dir / "steempeg" / "version.py").write_text('APP_VERSION_STR = "63"\n', encoding="utf-8")
            (install_dir / "cache").mkdir()
            (install_dir / "cache" / "settings.json").write_text('{"ok": true}', encoding="utf-8")
            (install_dir / "rendered_videos").mkdir()
            (install_dir / "rendered_videos" / "clip.mp4").write_bytes(b"video")
            old_launcher = install_dir / "Steempeg-linux"
            old_launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            old_launcher.chmod(0o755)
            broken_link = install_dir / "stale_broken_link"
            os.symlink("/nonexistent/target/steempeg", broken_link)

            # New release payload without +x on python/bin/python3.14.
            marker = base / "relaunched_args.txt"
            (source_dir / "steempeg").mkdir(parents=True)
            (source_dir / "steempeg" / "version.py").write_text('APP_VERSION_STR = "64"\n', encoding="utf-8")
            new_py = source_dir / "python" / "bin" / "python3.14"
            new_py.parent.mkdir(parents=True)
            new_py.write_text("#!/bin/sh\n", encoding="utf-8")
            new_py.chmod(0o644)
            new_launcher = source_dir / "Steempeg-linux"
            new_launcher.write_text(
                f'#!/bin/sh\nprintf "%s\\n" "$@" > "{marker}"\n',
                encoding="utf-8",
            )
            new_launcher.chmod(0o644)

            sh_path = update_install.write_deferred_install_sh(
                handler_pid=999999,
                exe_dir=str(install_dir),
                source_dir=str(source_dir),
                extract_root=str(extract_root),
                keep_backup=True,
                from_version="63",
                new_exe_name="Steempeg-linux",
            )
            try:
                chk = subprocess.run(["/bin/bash", "-n", sh_path], capture_output=True, text=True)
                self.assertEqual(chk.returncode, 0, chk.stderr)
                script_text = Path(sh_path).read_text(encoding="utf-8")
                self.assertIn("python/bin", script_text)
                self.assertIn('-L "$item"', script_text)

                run = subprocess.run(["/bin/bash", sh_path], cwd=str(install_dir), capture_output=True, text=True)
                self.assertEqual(run.returncode, 0, run.stderr)

                self.assertTrue((install_dir / "cache" / "settings.json").is_file())
                self.assertTrue((install_dir / "rendered_videos" / "clip.mp4").is_file())
                self.assertIn("64", (install_dir / "steempeg" / "version.py").read_text(encoding="utf-8"))
                self.assertIn("63", (install_dir / "old_version_v63" / "steempeg" / "version.py").read_text(encoding="utf-8"))
                self.assertFalse(broken_link.is_symlink())
                self.assertTrue((install_dir / "old_version_v63" / "stale_broken_link").is_symlink())
                self.assertTrue((install_dir / "python" / "bin" / "python3.14").stat().st_mode & stat.S_IXUSR)
                self.assertFalse(extract_root.exists())
                self.assertEqual(
                    marker.read_text(encoding="utf-8").splitlines(),
                    ["--updated-from", "63", "--backup-folder", "old_version_v63"],
                )
            finally:
                if os.path.exists(sh_path):
                    os.remove(sh_path)

    def test_deferred_install_sh_refuses_downloads_folder(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            downloads = base / "Downloads"
            downloads.mkdir()
            user_file = downloads / "important.txt"
            user_file.write_text("keep me", encoding="utf-8")
            extract_root = downloads / "_update_extracted"
            source_dir = extract_root / "Steempeg-linux"
            source_dir.mkdir(parents=True)
            (source_dir / "Steempeg-linux").write_text("#!/bin/sh\n", encoding="utf-8")

            sh_path = update_install.write_deferred_install_sh(
                handler_pid=999999,
                exe_dir=str(downloads),
                source_dir=str(source_dir),
                extract_root=str(extract_root),
                keep_backup=False,
                from_version="63",
                new_exe_name="Steempeg-linux",
            )
            try:
                run = subprocess.run(["/bin/bash", sh_path], cwd=str(downloads), capture_output=True, text=True)
                self.assertNotEqual(run.returncode, 0)
                self.assertTrue(user_file.is_file())
            finally:
                if os.path.exists(sh_path):
                    os.remove(sh_path)


if __name__ == "__main__":
    unittest.main()
