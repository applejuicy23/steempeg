"""Client platform detection and runtime info for About / Client Information."""
from __future__ import annotations

import functools
import glob
import os
import platform as _platform
import re
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from steempeg.infra.paths import is_frozen_build
from steempeg.version import APP_UPDATE_CHANNEL, APP_VERSION_STR

EDGECUT_BASE_VERSION = "0.2.0"

_VIDEO_ADAPTER_CLASS_KEY = (
    r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"
)
_GPU_CLASS_MARKERS = (
    "VGA compatible controller",
    "3D controller",
    "Display controller",
)
_TOOL_VERSION_RE = re.compile(r"^\S+\s+version\s+(\S+)")


@dataclass(frozen=True)
class ClientPlatform:
    """Normalized client OS/distro identity and associated UI badge icon."""

    kind: str
    label: str
    icon_asset: str


def parse_os_release(text: str) -> dict[str, str]:
    """Parse ``os-release`` KEY=VALUE lines, stripping surrounding quotes."""
    result: dict[str, str] = {}
    for raw_line in (text or "").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in {'"', "'"}:
            val = val[1:-1]
        if key:
            result[key] = val
    return result


def read_os_release() -> dict[str, str]:
    """Read ``/etc/os-release`` or ``/usr/lib/os-release``; return ``{}`` on failure."""
    for candidate in ("/etc/os-release", "/usr/lib/os-release"):
        try:
            with open(candidate, encoding="utf-8") as fh:
                return parse_os_release(fh.read())
        except OSError:
            continue
    return {}


def detect_client_platform(
    *,
    platform: str | None = None,
    os_release: dict[str, str] | None = None,
    windows_build: int | None = None,
    steamdeck: bool | None = None,
) -> ClientPlatform:
    """Detect client OS/distro badge without invoking slow subprocesses."""
    plat = (platform if platform is not None else sys.platform).lower()
    if plat == "win32":
        if windows_build is None:
            try:
                build = int(sys.getwindowsversion().build)
            except Exception:
                build = 0
        else:
            build = int(windows_build)
        label = "Windows 11" if build >= 22000 else "Windows 10"
        return ClientPlatform("windows", label, "windows.png")

    if plat.startswith("linux"):
        rel = os_release if os_release is not None else read_os_release()
        id_ = (rel.get("ID") or "").strip().lower()
        name = (rel.get("NAME") or "").strip()
        # Check Bazzite before Steam Deck, because Bazzite runs on Deck hardware too.
        if "bazzite" in id_ or "bazzite" in name.lower():
            return ClientPlatform("bazzite", "Bazzite", "bazzitelogo.svg")
        if steamdeck is None:
            try:
                from steempeg.infra.linux_gpu import is_steamdeck_like

                is_deck = bool(is_steamdeck_like())
            except Exception:
                is_deck = False
        else:
            is_deck = bool(steamdeck)
        if is_deck or id_ == "steamos":
            return ClientPlatform("steamdeck", "Steam Deck (SteamOS)", "steamdeck.png")
        short = name
        for suffix in (" GNU/Linux", " Linux"):
            if short.endswith(suffix):
                short = short[: -len(suffix)].strip()
                break
        label = f"Linux ({short})" if short else "Linux"
        return ClientPlatform("linux", label, "linux.png")

    if plat == "darwin":
        return ClientPlatform("macos", "macOS", "")

    sys_name = ""
    try:
        sys_name = _platform.system().strip()
    except Exception:
        sys_name = ""
    return ClientPlatform("other", sys_name or "Unknown", "")


@functools.lru_cache(maxsize=1)
def client_platform() -> ClientPlatform:
    """Cached client platform descriptor for the current process."""
    return detect_client_platform()


def is_bazzite_client() -> bool:
    """True when Steempeg is running on Bazzite Linux."""
    return client_platform().kind == "bazzite"


def _cpu_name() -> str:
    name = ""
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"HARDWARE\DESCRIPTION\System\CentralProcessor\0",
            ) as key:
                val, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                name = str(val or "").strip()
        except Exception:
            name = ""
    elif sys.platform.startswith("linux"):
        try:
            with open("/proc/cpuinfo", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    if line.lower().startswith("model name") and ":" in line:
                        name = line.split(":", 1)[1].strip()
                        if name:
                            break
        except OSError:
            name = ""

    if not name:
        try:
            name = (_platform.processor() or "").strip()
        except Exception:
            name = ""
    if not name:
        name = "Unknown"

    try:
        import psutil

        cores = psutil.cpu_count(logical=False)
        threads = psutil.cpu_count(logical=True)
        if cores and threads:
            name = f"{name} ({cores} cores / {threads} threads)"
        elif threads:
            name = f"{name} ({threads} threads)"
    except Exception:
        pass
    return name


def _gpu_names() -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def _add(item: str) -> None:
        cleaned = (item or "").strip()
        if not cleaned or cleaned in seen:
            return
        seen.add(cleaned)
        found.append(cleaned)

    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                _VIDEO_ADAPTER_CLASS_KEY,
            ) as class_key:
                idx = 0
                while True:
                    try:
                        subname = winreg.EnumKey(class_key, idx)
                    except OSError:
                        break
                    idx += 1
                    if not subname.isdigit():
                        continue
                    try:
                        with winreg.OpenKey(class_key, subname) as dev_key:
                            desc, _ = winreg.QueryValueEx(dev_key, "DriverDesc")
                    except OSError:
                        continue
                    text = str(desc or "").strip()
                    if text and "microsoft basic render driver" not in text.lower():
                        _add(text)
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            proc = subprocess.run(
                ["lspci"],
                capture_output=True,
                text=True,
                timeout=3,
            )
            if proc.returncode == 0:
                for line in proc.stdout.splitlines():
                    if any(marker in line for marker in _GPU_CLASS_MARKERS):
                        if ": " in line:
                            _add(line.split(": ", 1)[1])
        except Exception:
            pass
        if not found:
            for uevent in sorted(glob.glob("/sys/class/drm/card*/device/uevent")):
                try:
                    with open(uevent, encoding="utf-8", errors="replace") as fh:
                        for line in fh:
                            if line.startswith("DRIVER="):
                                _add(line.split("=", 1)[1])
                                break
                except OSError:
                    continue

    return found or ["Unknown"]


def _ram_total() -> str:
    try:
        import psutil

        total_gb = psutil.virtual_memory().total / (1024**3)
        return f"{total_gb:.1f} GB"
    except Exception:
        return "Unknown"


def _tool_version(exe: str) -> str:
    if not exe:
        return "Not found"
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if sys.platform == "win32" else 0
    try:
        proc = subprocess.run(
            [exe, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=flags,
        )
        out = (proc.stdout or proc.stderr or "").strip()
        if proc.returncode != 0 or not out:
            return "Not found"
        first_line = out.splitlines()[0].strip()
        match = _TOOL_VERSION_RE.match(first_line)
        if match:
            return match.group(1)
        return first_line[:80]
    except Exception:
        return "Not found"


def _system_os_summary() -> str:
    plat = client_platform()
    if plat.kind == "windows":
        try:
            build = int(sys.getwindowsversion().build)
            return f"{plat.label} (build {build})"
        except Exception:
            return plat.label
    if sys.platform.startswith("linux"):
        rel = read_os_release()
        base = (rel.get("PRETTY_NAME") or "").strip() or plat.label
        try:
            kernel = _platform.release().strip()
        except Exception:
            kernel = ""
        return f"{base} · kernel {kernel}" if kernel else base
    return plat.label


def _resolve_update_channel() -> str:
    """Resolve the effective update channel (honoring Linux/Deck fallback when unbaked)."""
    try:
        from steempeg.services.release_catalog import update_channel

        channel = str(update_channel() or "").strip().lower()
        if channel:
            return channel
    except Exception:
        pass
    baked = str(APP_UPDATE_CHANNEL or "").strip().lower()
    if baked:
        return baked
    return "windows" if sys.platform == "win32" else "linux"


def _resolve_pyside_version(pyside_mod=None, qtcore_mod=None) -> str:
    """Return PySide6 version even when top-level ``PySide6.__version__`` is ``None``."""
    for mod in (pyside_mod, qtcore_mod):
        ver = getattr(mod, "__version__", None) if mod is not None else None
        if isinstance(ver, str) and ver.strip():
            return ver.strip()
    import importlib.metadata

    for pkg_name in ("PySide6", "PySide6-Essentials"):
        try:
            meta_ver = str(importlib.metadata.version(pkg_name) or "").strip()
            if meta_ver:
                return meta_ver
        except Exception:
            continue
    return "Unknown"


def _resolve_pyav_version() -> str:
    """Resolve PyAV version via metadata first so Windows Qt never loads av DLLs."""
    try:
        import importlib.metadata

        meta_ver = str(importlib.metadata.version("av") or "").strip()
        if meta_ver:
            return meta_ver
    except Exception:
        pass
    if sys.platform != "win32":
        try:
            import av

            return str(getattr(av, "__version__", "") or "Unknown")
        except Exception:
            return "Not found"
    return "Not found"


@functools.lru_cache(maxsize=1)
def _static_sections() -> tuple[
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str]],
    list[tuple[str, str]],
]:
    from steempeg.core.rendered_media import resolve_ffmpeg_exe, resolve_ffprobe_exe

    try:
        arch = _platform.machine() or "Unknown"
    except Exception:
        arch = "Unknown"

    system_rows = [
        ("OS", _system_os_summary()),
        ("Architecture", arch),
        ("CPU", _cpu_name()),
        ("GPU", "; ".join(_gpu_names())),
        ("RAM", _ram_total()),
    ]
    steempeg_rows = [
        ("Version", f"v{APP_VERSION_STR}"),
        ("Update channel", _resolve_update_channel()),
        ("Build", "Packaged" if is_frozen_build() else "Source"),
    ]

    pyav_ver = _resolve_pyav_version()

    media_static_rows = [
        ("FFmpeg", _tool_version(resolve_ffmpeg_exe())),
        ("FFprobe", _tool_version(resolve_ffprobe_exe())),
        ("PyAV", pyav_ver),
        ("edgecut", f"{EDGECUT_BASE_VERSION} (Modified)"),
    ]

    try:
        import PySide6
        from PySide6 import QtCore
        from PySide6.QtCore import qVersion

        pyside_ver = _resolve_pyside_version(PySide6, QtCore)
        qt_ver = str(qVersion() or "Unknown")
    except Exception:
        pyside_ver = "Not found"
        qt_ver = "Not found"

    runtime_rows = [
        ("Python", f"{_platform.python_version()} ({_platform.python_implementation()})"),
        ("PySide6", pyside_ver),
        ("Qt", qt_ver),
    ]
    return system_rows, steempeg_rows, media_static_rows, runtime_rows


def detect_linux_session(
    *,
    platform: str | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """Return a concise Linux session/desktop summary (e.g. ``Wayland (KDE)``), or ``""``."""
    plat = (platform if platform is not None else sys.platform).lower()
    if not plat.startswith("linux"):
        return ""
    source = env if env is not None else os.environ
    raw_type = (source.get("XDG_SESSION_TYPE") or "").strip().lower()
    if raw_type == "wayland":
        session = "Wayland"
    elif raw_type == "x11":
        session = "X11"
    elif raw_type == "tty":
        session = "TTY"
    elif raw_type:
        session = raw_type.title()
    elif (source.get("WAYLAND_DISPLAY") or "").strip():
        session = "Wayland"
    elif (source.get("DISPLAY") or "").strip():
        session = "X11"
    else:
        session = ""

    desktop = (source.get("XDG_CURRENT_DESKTOP") or "").strip()
    if desktop:
        parts = [part.strip() for part in desktop.split(":") if part.strip()]
        desktop = " / ".join(parts)

    if session and desktop:
        return f"{session} ({desktop})"
    return session or desktop


def collect_client_info(
    *,
    mpv_version: str = "",
    display_summary: str = "",
) -> list[tuple[str, list[tuple[str, str]]]]:
    """Collect grouped system, app, media-engine, and runtime info rows."""
    sys_rows, app_rows, media_rows, rt_rows = _static_sections()
    system_list = list(sys_rows)
    disp = (display_summary or "").strip()
    if disp:
        system_list.append(("Display", disp))
    session = detect_linux_session()
    if session:
        system_list.append(("Session", session))
    mpv_text = (mpv_version or "").strip() or "Not loaded"
    return [
        ("System", system_list),
        ("Steempeg", list(app_rows)),
        ("Media engine", [*media_rows, ("MPV", mpv_text)]),
        ("Runtime", list(rt_rows)),
    ]


def collect_startup_env_lines(
    *,
    mpv_version: str = "",
    display_summary: str = "",
    shell_mode: str = "",
) -> list[str]:
    """Build a concise, copy-paste-ready environment header for startup logs."""
    try:
        sys_rows, app_rows, media_rows, rt_rows = _static_sections()
    except Exception:
        return [
            f"Steempeg: v{APP_VERSION_STR} | Build: "
            f"{'Packaged' if is_frozen_build() else 'Source'} | "
            f"Shell: {(shell_mode or 'desktop').strip()}",
            f"OS: {_system_os_summary()}",
        ]

    sys_map = dict(sys_rows)
    app_map = dict(app_rows)
    media_map = dict(media_rows)
    rt_map = dict(rt_rows)

    os_val = sys_map.get("OS", "Unknown")
    arch_val = sys_map.get("Architecture", "Unknown")
    lines = [
        f"OS: {os_val} [{arch_val}]",
        f"CPU: {sys_map.get('CPU', 'Unknown')}",
        f"GPU: {sys_map.get('GPU', 'Unknown')}",
        f"RAM: {sys_map.get('RAM', 'Unknown')}",
    ]
    disp = (display_summary or "").strip()
    if disp:
        lines.append(f"Display: {disp}")
    session = detect_linux_session()
    if session:
        lines.append(f"Session: {session}")
    lines.append(
        f"Steempeg: {app_map.get('Version', f'v{APP_VERSION_STR}')} | "
        f"Build: {app_map.get('Build', 'Unknown')} | "
        f"Channel: {app_map.get('Update channel', 'Unknown')} | "
        f"Shell: {(shell_mode or 'desktop').strip()}"
    )
    mpv_text = (mpv_version or "").strip() or "Not loaded"
    lines.append(
        f"Media: FFmpeg {media_map.get('FFmpeg', 'Not found')} | "
        f"FFprobe {media_map.get('FFprobe', 'Not found')} | "
        f"PyAV {media_map.get('PyAV', 'Not found')} | "
        f"MPV {mpv_text}"
    )
    lines.append(
        f"Runtime: Python {rt_map.get('Python', 'Unknown')} | "
        f"PySide6 {rt_map.get('PySide6', 'Unknown')} | "
        f"Qt {rt_map.get('Qt', 'Unknown')}"
    )
    return lines


def format_display_summary(
    *,
    logical_width: int,
    logical_height: int,
    dpr: float = 1.0,
    qt_live_percent: int | None = None,
    qt_scale_factor: str = "",
) -> str:
    """Format physical (Actual) and Qt logical/live display resolution."""
    qt_scale = (qt_scale_factor or "").strip()
    if logical_width <= 0 or logical_height <= 0:
        return f"QT_SCALE_FACTOR={qt_scale}" if qt_scale else ""

    safe_dpr = float(dpr) if (dpr and float(dpr) > 0) else 1.0
    actual_w = int(round(logical_width * safe_dpr))
    actual_h = int(round(logical_height * safe_dpr))
    if (actual_w, actual_h) != (logical_width, logical_height):
        summary = f"{actual_w}x{actual_h} (Actual) / {logical_width}x{logical_height} @ {safe_dpr:.2f}x"
    else:
        summary = f"{actual_w}x{actual_h} @ {safe_dpr:.2f}x"

    if qt_live_percent is not None:
        summary = f"{summary} (Qt Live {int(qt_live_percent)}%)"
        if qt_scale:
            summary = f"{summary} [QT_SCALE_FACTOR={qt_scale}]"
    elif qt_scale:
        summary = f"{summary} (QT_SCALE_FACTOR={qt_scale})"
    return summary


def format_client_info_text(
    sections: Sequence[tuple[str, Sequence[tuple[str, str]]]],
) -> str:
    """Format collected client info sections into copyable plain text."""
    blocks: list[str] = []
    for title, rows in sections:
        lines = [title]
        for key, value in rows:
            lines.append(f"  {key:<15}{value}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)
