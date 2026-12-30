"""Detached update process (--update-handler): download through launch."""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import zipfile

from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication

from steempeg.infra.paths import get_resource_path
from steempeg.ui.pro_appearance import themed_asset_path
from steempeg.services.update_install import (
    ensure_portable_executables,
    find_app_executable,
    resolve_extract_source,
    restore_zip_unix_modes,
    spawn_deferred_install,
    spawn_deferred_install_unix,
    write_deferred_install_bat,
    write_deferred_install_sh,
)
from steempeg.services.update_job import load_update_job
from steempeg.services.updater import UpdateDownloadThread
from steempeg.ui import design_tokens as tok
from steempeg.ui.update_progress_dialog import UpdateProgressDialog
from steempeg.ui.message_dialog import steempeg_critical


def _relaunch_main(exe_dir: str) -> None:
    """Start Steempeg again after a cancelled or failed update."""
    from steempeg.infra.paths import is_frozen_build, running_executable

    cmd: list[str]
    if sys.platform != "win32" and exe_dir:
        launcher = os.path.join(exe_dir, find_app_executable(exe_dir))
        if os.path.isfile(launcher) and os.access(launcher, os.X_OK):
            cmd = [launcher]
        else:
            exe = running_executable()
            if not exe or not os.path.isfile(exe):
                logging.error("UPDATE_HANDLER: cannot relaunch, missing %s", exe)
                return
            cmd = [exe] if is_frozen_build() else [exe, "-m", "steempeg"]
    else:
        exe = running_executable()
        if not exe or not os.path.isfile(exe):
            logging.error("UPDATE_HANDLER: cannot relaunch, missing %s", exe)
            return
        cmd = [exe] if is_frozen_build() else [exe, "-m", "steempeg"]

    kwargs: dict = {"cwd": exe_dir or None, "close_fds": True}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0)
        kwargs["stdin"] = subprocess.DEVNULL
        kwargs["stdout"] = subprocess.DEVNULL
        kwargs["stderr"] = subprocess.DEVNULL
    else:
        kwargs["start_new_session"] = True
    logging.info("UPDATE_HANDLER: relaunch %s", cmd)
    subprocess.Popen(cmd, **kwargs)


def run_update_handler(job_path: str) -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    from steempeg.infra.tls_ca import ensure_tls_ca_bundle

    ensure_tls_ca_bundle()
    job = load_update_job(job_path)
    os.chdir(job.exe_dir)

    app = QApplication(sys.argv)
    icon_path = themed_asset_path("logo.ico")
    if os.path.isfile(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    theme = tok.chrome_theme_colors(job.chrome_theme)
    dialog = UpdateProgressDialog(
        f"v{job.target_version}",
        bar_color=theme["title_bar"],
        bg_color=theme["app_bg"],
    )
    dialog.show()

    state: dict = {"thread": None, "left": False, "handoff": False}

    def leave_and_relaunch() -> None:
        """Quit this updater and bring the app back. The install bat does its own launch."""
        if state["left"] or state["handoff"]:
            return
        state["left"] = True
        _relaunch_main(job.exe_dir)
        app.quit()

    def fail(message: str) -> None:
        dialog.set_phase("error")
        dialog.set_detail(message)
        steempeg_critical(dialog, "Update Failed", message)
        leave_and_relaunch()

    def on_download_done(success: bool, filepath: str, asset_name: str) -> None:
        if not success:
            if not filepath and not asset_name:
                leave_and_relaunch()
                return
            fail(filepath or "Download was cancelled or failed.")
            return
        try:
            dialog.set_phase("extract", percent=72)
            dialog.set_detail("Unpacking release archive…")
            QApplication.processEvents()

            extract_root = os.path.join(job.exe_dir, "_update_extracted")
            if os.path.exists(extract_root):
                shutil.rmtree(extract_root, ignore_errors=True)
            os.makedirs(extract_root, exist_ok=True)
            with zipfile.ZipFile(filepath, "r") as archive:
                archive.extractall(extract_root)
                # 3.14+ no longer restores +x from zip metadata.
                restore_zip_unix_modes(archive, extract_root)

            source_dir = resolve_extract_source(extract_root)
            ensure_portable_executables(source_dir)
            new_exe_name = find_app_executable(source_dir)

            dialog.set_phase("install", percent=85)
            dialog.set_detail("Preparing file replacement…")
            QApplication.processEvents()
            # The deferred script starts Steempeg. This process must not launch a second one.
            state["handoff"] = True

            if sys.platform == "win32":
                bat_path = write_deferred_install_bat(
                    handler_pid=os.getpid(),
                    exe_dir=job.exe_dir,
                    source_dir=source_dir,
                    extract_root=extract_root,
                    keep_backup=job.keep_backup,
                    from_version=job.from_version,
                    new_exe_name=new_exe_name,
                    tmp_asset_name=asset_name,
                )
                spawn_deferred_install(bat_path, job.exe_dir)
            else:
                sh_path = write_deferred_install_sh(
                    handler_pid=os.getpid(),
                    exe_dir=job.exe_dir,
                    source_dir=source_dir,
                    extract_root=extract_root,
                    keep_backup=job.keep_backup,
                    from_version=job.from_version,
                    new_exe_name=new_exe_name,
                    tmp_asset_name=asset_name,
                )
                spawn_deferred_install_unix(sh_path, job.exe_dir)

            dialog.set_phase("launch")
            dialog.set_detail("Closing updater, then installing and starting Steempeg…")
            QApplication.processEvents()

            QTimer.singleShot(400, dialog.close)
            QTimer.singleShot(500, app.quit)
        except Exception as exc:
            logging.exception("UPDATE_HANDLER: install failed")
            fail(str(exc))

    thread = UpdateDownloadThread(
        job.url,
        job.exe_dir,
        job.asset_name,
        expected_size=getattr(job, "expected_size", None),
        expected_sha256=getattr(job, "expected_sha256", None),
    )
    state["thread"] = thread

    def on_progress(percent: int, text: str) -> None:
        dialog.set_download_progress(percent, text)

    thread.progress_signal.connect(on_progress)
    thread.finished_signal.connect(on_download_done)
    dialog.cancel_requested.connect(thread.cancel)
    thread.start()

    return app.exec()
