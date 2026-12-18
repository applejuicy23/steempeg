"""Restart the running Steempeg process (Settings → Restart app)."""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

_log = logging.getLogger(__name__)


def restart_application(app_obj=None) -> None:
    """Spawn a fresh process, release the single-instance lock, then quit.

    Must unlock before ``startDetached`` or the new instance hits Already Running.
    """
    from PySide6.QtCore import QProcess
    from PySide6.QtWidgets import QApplication

    from steempeg.infra.paths import is_frozen_build, running_executable

    bridge = getattr(app_obj, "_instance_bridge", None) if app_obj is not None else None
    if bridge is not None:
        try:
            close_fn = getattr(bridge, "close", None)
            if callable(close_fn):
                close_fn()
            else:
                server = getattr(bridge, "_server", None)
                if server is not None:
                    server.close()
        except Exception as exc:
            _log.debug("Could not close instance bridge before restart: %s", exc)

    lock = getattr(app_obj, "_instance_lock", None) if app_obj is not None else None
    if lock is not None:
        try:
            lock.unlock()
        except Exception as exc:
            _log.debug("Could not unlock instance lock before restart: %s", exc)
        try:
            delattr(app_obj, "_instance_lock")
        except Exception:
            pass

    exe = running_executable()
    # The user restarts from a visible window, so the new process must show it too.
    argv = [arg for arg in sys.argv if arg != "--background"]
    pack_root = (os.environ.get("STEEMPEG_PACK_ROOT") or "").strip() if sys.platform.startswith("linux") else ""
    pack_launcher = os.path.join(pack_root, "Steempeg-linux") if pack_root else ""
    if pack_launcher and os.path.isfile(pack_launcher):
        ok = QProcess.startDetached(pack_launcher, argv[1:])
    elif is_frozen_build():
        # Frozen: argv[0] is the exe; only pass trailing args.
        ok = QProcess.startDetached(exe, argv[1:])
    elif Path(argv[0]).name == "__main__.py":
        # Keep package imports working when the current process was started with -m.
        ok = QProcess.startDetached(exe, ["-m", "steempeg", *argv[1:]])
    else:
        ok = QProcess.startDetached(exe, argv)
    if not ok:
        _log.error("QProcess.startDetached failed for restart (%s %s)", exe, argv)
        return

    tray = getattr(app_obj, "_tray", None) if app_obj is not None else None
    if tray is not None:
        tray.mark_quitting()
    if sys.platform != "win32":
        ui = getattr(app_obj, "ui", None) if app_obj is not None else None
        if ui is not None:
            try:
                ui.hide()
            except Exception:
                pass
        try:
            logging.shutdown()
        except Exception:
            pass
        os._exit(0)
    qapp = QApplication.instance()
    if qapp is not None:
        qapp.quit()
    else:
        raise SystemExit(0)
