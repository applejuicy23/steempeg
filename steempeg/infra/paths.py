"""Filesystem path helpers and small OS actions.

No Qt in here.
"""
import logging
import ntpath
import os
import posixpath
import shutil
import subprocess
import sys
from pathlib import Path

# Repo root, resolved from this file: steempeg/infra/paths.py -> steempeg/infra -> steempeg -> root.
# We anchor on the package layout instead of __file__ directly so asset lookups keep
# pointing at the project root, not at the steempeg/infra folder.
_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# Bundled images/icons live under <root>/assets in source, and under <bundle>/assets when frozen.
_ASSETS_DIRNAME = "assets"


def is_frozen_build() -> bool:
    """True when running as a packed Steempeg.exe (PyInstaller or Nuitka), not from source.

    Nuitka does not set ``sys.frozen``; it marks every compiled module with ``__compiled__``.
    """
    return bool(getattr(sys, "frozen", False)) or "__compiled__" in globals()


def onefile_home() -> str | None:
    """Directory of the Nuitka onefile executable, when this process is its payload.

    The payload runs from a temporary unpack folder. Settings, cache and renders
    belong next to the file the user launched. Unset for standalone builds.
    """
    home = os.environ.get("NUITKA_ONEFILE_DIRECTORY", "").strip()
    if home and os.path.isdir(home):
        return os.path.abspath(home)
    return None


def running_executable() -> str:
    """Program file to start when this process should launch again.

    Nuitka standalone sets ``sys.executable`` to ``python.exe`` beside the
    binary and does not ship that file, so spawning it raises WinError 2.
    ``sys.argv[0]`` is the real ``Steempeg.exe``. A onefile payload must
    relaunch the executable the user started, not the copy in the temp folder.
    """
    original = os.environ.get("NUITKA_ORIGINAL_ARGV0", "").strip().strip('"')
    if original:
        if os.path.isfile(original):
            return os.path.abspath(original)
        home = onefile_home()
        if home:
            beside = os.path.join(home, os.path.basename(original))
            if os.path.isfile(beside):
                return os.path.abspath(beside)
    if is_frozen_build():
        install = os.path.dirname(os.path.abspath(sys.executable or (sys.argv[0] if sys.argv else "")))
        candidates = []
        if sys.argv and sys.argv[0]:
            candidates.append(os.path.abspath(sys.argv[0]))
        candidates.append(os.path.join(install, "Steempeg.exe"))
        candidates.append(os.path.join(install, "Steempeg"))
        for candidate in candidates:
            if not candidate or not os.path.isfile(candidate):
                continue
            if os.path.basename(candidate).lower() in {"python.exe", "pythonw.exe"}:
                continue
            return candidate
    return os.path.abspath(sys.executable or "")


def get_install_root() -> str:
    """Folder that owns the Steempeg install (launchers, bin/, logs/, cache/).

    * Frozen (PyInstaller / Nuitka): directory of the executable.
    * Portable Linux pack: directory with ``Steempeg-linux`` + ``venv/`` + ``steempeg/``.
    * Dev checkout: repository root.
    """
    if is_frozen_build():
        return os.path.dirname(os.path.abspath(sys.executable))

    # Portable pack often runs as ``venv/bin/python -m steempeg`` — climb out of venv.
    exe = os.path.abspath(sys.executable)
    parts = exe.replace("\\", "/").split("/")
    if "venv" in parts:
        idx = parts.index("venv")
        candidate = os.sep.join(parts[:idx]) if idx > 0 else str(_PROJECT_ROOT)
        if os.path.isfile(os.path.join(candidate, "Steempeg-linux")) or os.path.isdir(
            os.path.join(candidate, "steempeg")
        ):
            return candidate
    if os.path.isfile(os.path.join(str(_PROJECT_ROOT), "Steempeg-linux")):
        return str(_PROJECT_ROOT)
    return str(_PROJECT_ROOT)


def get_resource_path(relative_path):
    """Resolve a bundled asset (lives under assets/) for both the frozen build and a plain source run."""
    if is_frozen_build():
        base_dir = get_install_root()
        direct_path = os.path.join(base_dir, _ASSETS_DIRNAME, relative_path)
        if os.path.exists(direct_path):
            return direct_path
        # Fall back to the PyInstaller temp extraction dir if present.
        if hasattr(sys, "_MEIPASS"):
            return os.path.join(sys._MEIPASS, _ASSETS_DIRNAME, relative_path)
        return direct_path
    # Portable pack + dev: assets next to install root.
    pack = os.path.join(get_install_root(), _ASSETS_DIRNAME, relative_path)
    if os.path.exists(pack):
        return pack
    return os.path.join(str(_PROJECT_ROOT), _ASSETS_DIRNAME, relative_path)


def get_save_directory():
    """Return the default folder where the program saves videos, caches and logs."""
    return onefile_home() or get_install_root()


def display_path(path: str) -> str:
    """Return a path string suitable for UI display (native casing when possible)."""
    if not path:
        return path
    if os.name == "nt":
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(32768)
            if ctypes.windll.kernel32.GetLongPathNameW(path, buf, 32768):
                resolved = buf.value
                if resolved:
                    return resolved
        except Exception:
            pass
    return path


# Capture before app.main configures Qt for its embedded X11 player. External
# applications must retain the desktop's own platform/theme and GL selection.
_DESKTOP_ENV_KEYS = (
    "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME", "QT_XCB_GL_INTEGRATION",
    "QT_SCALE_FACTOR",
    "QT_STYLE_OVERRIDE", "QT_LOGGING_RULES", "QT_PLUGIN_PATH",
    "QT_QPA_PLATFORM_PLUGIN_PATH", "FONTCONFIG_FILE", "LIBGL_ALWAYS_SOFTWARE",
    "GALLIUM_DRIVER", "QT_OPENGL",
)
_INITIAL_DESKTOP_ENV = {key: os.environ.get(key) for key in _DESKTOP_ENV_KEYS}


def _linux_desktop_env() -> dict[str, str]:
    """Best-effort session env for ``xdg-open`` / ``kde-open`` on Linux.

    Steempeg is sometimes launched without ``DBUS_SESSION_BUS_ADDRESS`` or
    ``XDG_RUNTIME_DIR`` (Steam shortcut, terminal, distrobox). KDE helpers need
    those even when Qt itself already connected to the display.
    """
    env = os.environ.copy()
    for key, original in _INITIAL_DESKTOP_ENV.items():
        if original is None:
            env.pop(key, None)
        else:
            env[key] = original
    pack_root = env.pop("STEEMPEG_PACK_ROOT", "")
    if pack_root:
        # The portable launcher sets these before Python can snapshot the session.
        if env.get("QT_QPA_PLATFORM") == "xcb":
            env.pop("QT_QPA_PLATFORM")
        root = os.path.realpath(pack_root)
        for key in ("LD_LIBRARY_PATH", "PATH"):
            if key not in env:
                continue
            entries = [
                entry for entry in env[key].split(os.pathsep)
                if entry and not os.path.realpath(entry).startswith(root + os.sep)
                and os.path.realpath(entry) != root
            ]
            if entries:
                env[key] = os.pathsep.join(entries)
            else:
                del env[key]
    try:
        uid = os.getuid()
    except AttributeError:
        return env

    runtime = (env.get("XDG_RUNTIME_DIR") or "").strip()
    if not runtime or not os.path.isdir(runtime):
        candidate = f"/run/user/{uid}"
        if os.path.isdir(candidate):
            env["XDG_RUNTIME_DIR"] = candidate
            runtime = candidate

    if runtime and not (env.get("DBUS_SESSION_BUS_ADDRESS") or "").strip():
        bus = os.path.join(runtime, "bus")
        if os.path.exists(bus):
            env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={bus}"

    return env


def _linux_open_commands(path: str) -> list[list[str]]:
    """Ordered desktop open helpers for ``path`` (Linux only)."""
    norm = path
    desktop = (
        os.environ.get("XDG_CURRENT_DESKTOP")
        or os.environ.get("XDG_SESSION_DESKTOP")
        or os.environ.get("DESKTOP_SESSION")
        or ""
    ).lower()
    kde = "kde" in desktop or "plasma" in desktop

    ordered: list[str] = []
    if kde:
        ordered.extend(["kde-open5", "kde-open"])
    ordered.append("xdg-open")
    if not kde:
        ordered.extend(["kde-open5", "kde-open"])
    ordered.append("gio")

    cmds: list[list[str]] = []
    seen: set[str] = set()
    for name in ordered:
        if name in seen:
            continue
        seen.add(name)
        if name == "gio":
            if shutil.which("gio") is not None:
                cmds.append(["gio", "open", norm])
        elif shutil.which(name) is not None:
            cmds.append([name, norm])
    return cmds


def _spawn_detached(
    cmd: list[str],
    *,
    new_session: bool | None = None,
    env: dict[str, str] | None = None,
    diagnose: bool = False,
) -> None:
    """Start ``cmd`` without blocking the Qt UI thread.

    Linux ``xdg-open`` / some file managers wait until the helper exits if launched
    via ``subprocess.run``, which freezes Steempeg after «Open file» / Play video.

    For desktop open/reveal helpers, keep ``new_session=False`` so the child stays
    on the user's DBus/display session (KDE's ``kde-open`` aborts when detached).
    """
    kwargs: dict = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "stdin": subprocess.DEVNULL,
        "close_fds": True,
    }
    if env is not None:
        kwargs["env"] = env
    if sys.platform == "win32":
        # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP — don't wait on the child.
        kwargs["creationflags"] = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(
            subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200
        )
    elif new_session if new_session is not None else False:
        # Opt-in only (updates / long-lived helpers). Default False on Linux so
        # xdg-open keeps session bus + DISPLAY.
        kwargs["start_new_session"] = True
    if diagnose and sys.platform.startswith("linux"):
        import threading
        import uuid
        from datetime import datetime

        logs_dir = os.path.join(get_save_directory(), "logs")
        os.makedirs(logs_dir, exist_ok=True)
        trace_path = os.path.join(logs_dir, "desktop_open_" +
                                 datetime.now().strftime("%Y%m%d_%H%M%S") +
                                 "_" + uuid.uuid4().hex[:8] + ".log")
        with open(trace_path, "w", encoding="utf-8") as trace:
            trace.write(f"Command: {cmd!r}\n")
            selected_env = env if env is not None else os.environ
            for key in ("XDG_CURRENT_DESKTOP", "QT_QPA_PLATFORM", "QT_QPA_PLATFORMTHEME",
                        "QT_XCB_GL_INTEGRATION", "QT_PLUGIN_PATH", "LD_LIBRARY_PATH",
                        "FONTCONFIG_FILE"):
                trace.write(f"{key}={selected_env.get(key, '<unset>')}\n")
            trace.flush()
            kwargs.update(stdout=trace, stderr=subprocess.STDOUT)
            process = subprocess.Popen(cmd, **kwargs)
        logging.info("[desktop-open] dispatched pid=%s command=%r diagnostics=%s",
                     process.pid, cmd, trace_path)

        def observe_exit():
            try:
                code = process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                logging.info("[desktop-open] helper pid=%s still running after 15s; "
                             "this does not confirm playback; diagnostics=%s", process.pid, trace_path)
                code = process.wait()
            with open(trace_path, "a", encoding="utf-8") as trace:
                trace.write(f"\nHelper exit code: {code}\n")
            log = logging.warning if code else logging.info
            log("[desktop-open] helper exited pid=%s code=%s diagnostics=%s "
                "(helper success does not confirm player startup)", process.pid, code, trace_path)

        threading.Thread(target=observe_exit, name="desktop-open-diagnostics", daemon=True).start()
    else:
        subprocess.Popen(cmd, **kwargs)


def open_path_with_default_app(path: str) -> None:
    """Open a file or folder with the OS default handler."""
    if not path:
        return
    norm = os.path.abspath(os.path.normpath(path))
    if not os.path.exists(norm):
        logging.warning("Cannot open — path does not exist: %s", norm)
        return
    if sys.platform == "win32":
        os.startfile(norm)  # noqa: S606
    elif sys.platform == "darwin":
        _spawn_detached(["open", norm])
    else:
        env = _linux_desktop_env()
        last_exc: Exception | None = None
        for cmd in _linux_open_commands(norm):
            try:
                _spawn_detached(cmd, new_session=False, env=env, diagnose=True)
                return
            except OSError as exc:
                last_exc = exc
                logging.debug("Open helper %s failed for %s: %s", cmd[0], norm, exc)
                continue
        logging.warning(
            "Could not open %s — no desktop helper succeeded (%s)",
            norm,
            last_exc or "no helpers installed",
        )
        if last_exc is not None:
            raise last_exc


def open_text_file(path: str) -> None:
    """Open a text/log file in a sensible editor for the current OS."""
    if not path or not os.path.isfile(path):
        return
    norm = os.path.abspath(path)
    if sys.platform == "win32":
        subprocess.Popen(["notepad.exe", norm])
        return
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-t", norm])
        return
    open_path_with_default_app(norm)


def open_in_file_manager(path, *, reveal: bool = False):
    """Open a file or folder in the OS file manager.

    With ``reveal=True``, highlight ``path`` in its parent window when supported.
    """
    if not path:
        return
    norm = os.path.normpath(path)
    if reveal:
        reveal_in_file_manager(norm)
        return
    open_path_with_default_app(norm)


def _shell32_with_pidl_prototypes():
    """Shell32 with PIDL functions typed as pointers.

    Without explicit prototypes ctypes returns ``c_int`` and cuts 64-bit PIDLs in
    half — Explorer then gets garbage and opens Documents instead of the clip.
    """
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    shell32.ILCreateFromPathW.restype = ctypes.c_void_p
    shell32.ILCreateFromPathW.argtypes = [wintypes.LPCWSTR]
    shell32.ILFindLastID.restype = ctypes.c_void_p
    shell32.ILFindLastID.argtypes = [ctypes.c_void_p]
    shell32.ILFree.argtypes = [ctypes.c_void_p]
    shell32.SHOpenFolderAndSelectItems.argtypes = [
        ctypes.c_void_p,
        wintypes.UINT,
        ctypes.POINTER(ctypes.c_void_p),
        wintypes.DWORD,
    ]
    return shell32


def _reveal_windows(path: str) -> bool:
    """Select ``path`` in Explorer, even when that folder is already open.

    ``explorer /select,`` often does nothing if a window for the parent folder is
    already up. Shell32's SHOpenFolderAndSelectItems brings that window forward
    and highlights the item instead of silently no-oping.
    """
    import ctypes

    abs_path = os.path.abspath(path)
    try:
        ole32 = ctypes.windll.ole32
        shell32 = _shell32_with_pidl_prototypes()
        ole32.CoInitialize(None)
        pidl = shell32.ILCreateFromPathW(abs_path)
        if not pidl:
            return False
        try:
            # cidl=0: treat pidl as the fully-qualified item to open+select.
            hr = shell32.SHOpenFolderAndSelectItems(pidl, 0, None, 0)
            return int(hr) >= 0
        finally:
            shell32.ILFree(pidl)
    except Exception:
        return False


def _reveal_windows_many(parent: str, items: list[str]) -> bool:
    """One Explorer window on ``parent`` with every path in ``items`` selected."""
    import ctypes

    try:
        ole32 = ctypes.windll.ole32
        shell32 = _shell32_with_pidl_prototypes()
        ole32.CoInitialize(None)
        folder = shell32.ILCreateFromPathW(parent)
        if not folder:
            return False
        children = [shell32.ILCreateFromPathW(p) for p in items]
        try:
            relative = [shell32.ILFindLastID(c) for c in children if c]
            if not relative:
                return False
            array = (ctypes.c_void_p * len(relative))(*relative)
            hr = shell32.SHOpenFolderAndSelectItems(folder, len(relative), array, 0)
            return int(hr) >= 0
        finally:
            for child in children:
                if child:
                    shell32.ILFree(child)
            shell32.ILFree(folder)
    except Exception:
        return False


def reveal_many_in_file_manager(paths) -> None:
    """Open the file manager once per parent folder with all ``paths`` selected."""
    groups: dict[str, list[str]] = {}
    for path in paths or []:
        if not path:
            continue
        norm = os.path.abspath(os.path.normpath(path))
        if os.path.exists(norm):
            groups.setdefault(os.path.dirname(norm), []).append(norm)
    for parent, items in groups.items():
        if len(items) > 1 and sys.platform == "win32" and _reveal_windows_many(parent, items):
            continue
        reveal_in_file_manager(items[0])


def reveal_in_file_manager(path: str) -> None:
    """Open the file manager with ``path`` selected/highlighted.

    If ``path`` is already visible in an open Explorer/Finder window, that window
    is brought forward and the item is re-selected — not silently ignored.
    """
    if not path:
        return
    norm = os.path.abspath(os.path.normpath(path))
    if os.path.exists(norm):
        if sys.platform == "win32":
            if _reveal_windows(norm):
                return
            # Fallback: attach path to /select, — split argv form is unreliable.
            subprocess.run(
                ["explorer", f"/select,{norm}"],
                check=False,
            )
        elif sys.platform == "darwin":
            _spawn_detached(["open", "-R", norm])
        else:
            env = _linux_desktop_env()
            # Only spawn helpers that exist — Popen "success" on a missing binary
            # raises, but a present binary that can't talk to the session used to
            # look like success after start_new_session detached from DBus.
            candidates = (
                ["dolphin", "--select", norm],
                ["nautilus", "--select", norm],
                ["nemo", "--select", norm],
                ["thunar", "--select", norm],
                ["pcmanfm", "--select", norm],
            )
            for cmd in candidates:
                if shutil.which(cmd[0]) is None:
                    continue
                try:
                    _spawn_detached(cmd, new_session=False, env=env)
                    return
                except OSError:
                    continue
            open_in_file_manager(os.path.dirname(norm) if os.path.isfile(norm) else norm)
        return

    parent = os.path.dirname(norm)
    if parent and os.path.isdir(parent):
        open_in_file_manager(parent)


_BTRFS_SUPER_MAGIC = 0x9123683E
_FS_NOCOW_FL = 0x00800000
_BTRFS_NOCOW_CACHE: dict[str, bool] = {}


def _is_linux_btrfs_path(path: str) -> bool:
    """True only on Linux when ``path`` resides on a Btrfs filesystem."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        import struct

        libc = ctypes.CDLL(None, use_errno=True)
        buf = ctypes.create_string_buffer(256)
        if libc.statfs(os.fsencode(path), buf) != 0:
            return False
        magic = struct.unpack_from("L", buf.raw, 0)[0]
        return magic == _BTRFS_SUPER_MAGIC
    except (OSError, AttributeError, ValueError):
        return False


def ensure_linux_btrfs_nocow(directory: str) -> bool:
    """Set Btrfs NOCOW (``+C``) on ``directory`` on Linux; safe no-op elsewhere.

    Never raises and caches results per resolved path. On non-Linux platforms,
    non-Btrfs filesystems (ext4, XFS, tmpfs, ...), or permission errors it
    quietly returns ``False``.
    """
    if not sys.platform.startswith("linux") or not directory or not os.path.isdir(directory):
        return False
    real = os.path.realpath(directory)
    if real in _BTRFS_NOCOW_CACHE:
        return _BTRFS_NOCOW_CACHE[real]
    if not _is_linux_btrfs_path(real):
        _BTRFS_NOCOW_CACHE[real] = False
        return False
    try:
        import ctypes
        import fcntl
        import struct

        long_size = ctypes.sizeof(ctypes.c_long)
        fs_ioc_getflags = (2 << 30) | (long_size << 16) | (0x66 << 8) | 1
        fs_ioc_setflags = (1 << 30) | (long_size << 16) | (0x66 << 8) | 2
        fd = os.open(real, os.O_RDONLY | os.O_DIRECTORY)
        try:
            buf = bytearray(long_size)
            fcntl.ioctl(fd, fs_ioc_getflags, buf, True)
            flags = struct.unpack("L", buf)[0]
            if flags & _FS_NOCOW_FL:
                _BTRFS_NOCOW_CACHE[real] = True
                return True
            fcntl.ioctl(fd, fs_ioc_setflags, struct.pack("L", flags | _FS_NOCOW_FL))
            logging.info("Btrfs NOCOW (+C) enabled on %s", real)
            _BTRFS_NOCOW_CACHE[real] = True
            return True
        finally:
            os.close(fd)
    except (OSError, ImportError, ValueError, AttributeError) as exc:
        logging.debug("Could not enable Btrfs NOCOW (+C) on %s: %s", real, exc)
        _BTRFS_NOCOW_CACHE[real] = False
        return False


def default_rendered_videos_dir() -> str:
    """Default library folder for finished exports (Rendered videos tab)."""
    return os.path.join(get_save_directory(), "rendered_videos")


def is_in_default_rendered_videos(file_path: str) -> bool:
    """True when ``file_path`` lives under the default ``rendered_videos`` folder."""
    if not file_path or not os.path.isfile(file_path):
        return False
    root = os.path.normcase(os.path.normpath(default_rendered_videos_dir()))
    path = os.path.normcase(os.path.normpath(file_path))
    try:
        return os.path.commonpath([root, path]) == root
    except ValueError:
        return False


def format_display_path(
    path: str | os.PathLike[str] | None,
    *,
    sep: str | None = None,
) -> str:
    """Normalize a user-facing filesystem path to native (or given) OS separators."""
    if path is None:
        return ""
    text = os.fspath(path).strip()
    if not text:
        return ""
    target = sep or os.sep
    if target == "\\":
        return ntpath.normpath(text.replace("/", "\\"))
    return posixpath.normpath(text.replace("\\", "/"))
