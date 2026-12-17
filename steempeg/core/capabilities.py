"""Detect which video encoders this machine's ffmpeg actually supports.

Pure logic - no Qt. Runs tiny throwaway ffmpeg encodes to see which encoders
work here, and relies on ffmpeg being on PATH (the app prepends ./bin at startup).
Results are persisted in the user cache keyed by ffmpeg binary and GPU driver
versions so warm launches skip spawning ffmpeg subprocesses.
"""
from __future__ import annotations

import concurrent.futures
import functools
import glob
import os
import shutil
import subprocess
import sys
import threading

_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_CACHE_SCHEMA = 1
_CACHE_LOCK = threading.RLock()
_DISK_LOADED_FP: dict | None = None
_DISK_ENCODER_CACHE: dict[str, bool] = {}
_DISK_VAAPI_CACHE: dict[str, str | None] = {}
_DRIVER_VERSIONS_CACHE: list[list[str]] | None = None

# Hardware first — CPU is a last-resort fallback, never the preferred default.
# (display name, codec to expose in the UI, codecs to probe — any success counts).
_HW_ENCODERS = [
    ("NVENC (NVIDIA GPU)", "h264_nvenc", ("hevc_nvenc", "h264_nvenc")),
    ("AMF (AMD GPU)", "h264_amf", ("hevc_amf", "h264_amf")),
    ("QuickSync (Intel GPU)", "h264_qsv", ("hevc_qsv", "h264_qsv")),
]
_CPU_ENCODER = ("CPU (Software)", "libx264")

_AV1_CODECS = ("libsvtav1", "av1_nvenc", "av1_amf", "av1_qsv", "av1_vaapi")
_OPTIONAL_VIDEO_CODECS = [
    ("AV1", _AV1_CODECS),
    ("VP9", ("libvpx-vp9",)),
]

_SOFTWARE_CODECS = frozenset({"libx264", "libx265", "libsvtav1", "libvpx-vp9"})
_VAAPI_CODECS = {
    "h264_vaapi": "libx264",
    "hevc_vaapi": "libx265",
    "av1_vaapi": "libsvtav1",
}


def _capabilities_cache_path() -> str | None:
    try:
        from steempeg.infra.paths import get_save_directory

        base = get_save_directory()
        return os.path.join(base, "cache", "capabilities_cache.json") if base else None
    except Exception:
        return None


def _windows_display_drivers() -> list[list[str]]:
    """Fast registry read of display adapter descriptions and driver versions."""
    global _DRIVER_VERSIONS_CACHE
    if _DRIVER_VERSIONS_CACHE is not None:
        return _DRIVER_VERSIONS_CACHE
    if sys.platform != "win32":
        _DRIVER_VERSIONS_CACHE = []
        return _DRIVER_VERSIONS_CACHE
    rows: list[list[str]] = []
    try:
        import winreg

        cls_path = (
            r"SYSTEM\CurrentControlSet\Control\Class"
            r"\{4d36e968-e325-11ce-bfc1-08002be10318}"
        )
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, cls_path) as cls_key:
            idx = 0
            while True:
                try:
                    sub = winreg.EnumKey(cls_key, idx)
                except OSError:
                    break
                idx += 1
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(cls_key, sub) as drv_key:
                        desc = str(winreg.QueryValueEx(drv_key, "DriverDesc")[0] or "").strip()
                        ver = str(winreg.QueryValueEx(drv_key, "DriverVersion")[0] or "").strip()
                        if desc or ver:
                            rows.append([desc, ver])
                except OSError:
                    continue
    except Exception:
        rows = []
    rows.sort()
    _DRIVER_VERSIONS_CACHE = rows
    return _DRIVER_VERSIONS_CACHE


def _ffmpeg_binary_fingerprint() -> list | None:
    exe = shutil.which("ffmpeg")
    if not exe:
        return None
    real = os.path.realpath(exe)
    try:
        st = os.stat(real)
        return [real, int(st.st_size), int(st.st_mtime_ns)]
    except OSError:
        return [real, 0, 0]


def _capabilities_fingerprint() -> dict:
    fp: dict = {
        "schema": _CACHE_SCHEMA,
        "platform": sys.platform,
        "ffmpeg": _ffmpeg_binary_fingerprint(),
    }
    if sys.platform == "win32":
        fp["drivers"] = _windows_display_drivers()
    elif sys.platform.startswith("linux"):
        fp["vaapi_nodes"] = sorted(glob.glob("/dev/dri/renderD*"))
        fp["probe_hwenc"] = os.environ.get("STEEMPEG_PROBE_HWENC", "1")
    return fp


def _cache_disabled() -> bool:
    return (
        os.environ.get("STEEMPEG_REFRESH_CAPABILITIES") == "1"
        or os.environ.get("STEEMPEG_NO_CAPABILITIES_CACHE") == "1"
    )


def _ensure_disk_cache_loaded() -> dict:
    global _DISK_LOADED_FP
    fp = _capabilities_fingerprint()
    if _cache_disabled():
        return fp
    with _CACHE_LOCK:
        if _DISK_LOADED_FP == fp:
            return fp
        _DISK_ENCODER_CACHE.clear()
        _DISK_VAAPI_CACHE.clear()
        _DISK_LOADED_FP = fp
        path = _capabilities_cache_path()
        if not path:
            return fp
        try:
            from steempeg.infra.cache import read_json

            payload = read_json(path)
        except Exception:
            payload = {}
        if isinstance(payload, dict) and payload.get("fingerprint") == fp:
            encs = payload.get("encoders")
            if isinstance(encs, dict):
                for key, val in encs.items():
                    if isinstance(key, str) and isinstance(val, bool):
                        _DISK_ENCODER_CACHE[key] = val
            vaapi = payload.get("vaapi")
            if isinstance(vaapi, dict):
                for key, val in vaapi.items():
                    if isinstance(key, str) and (val is None or isinstance(val, str)):
                        _DISK_VAAPI_CACHE[key] = val
    return fp


def _save_disk_cache_locked(fp: dict) -> None:
    if os.environ.get("STEEMPEG_NO_CAPABILITIES_CACHE") == "1":
        return
    path = _capabilities_cache_path()
    if not path:
        return
    try:
        from steempeg.infra.cache import write_json

        write_json(
            path,
            {
                "fingerprint": fp,
                "encoders": dict(_DISK_ENCODER_CACHE),
                "vaapi": dict(_DISK_VAAPI_CACHE),
            },
        )
    except Exception:
        pass


def clear_capabilities_cache() -> None:
    """Reset in-memory and session probe caches (useful for tests/manual refresh)."""
    global _DISK_LOADED_FP, _DRIVER_VERSIONS_CACHE
    _encoder_works.cache_clear()
    _probe_vaapi_device.cache_clear()
    with _CACHE_LOCK:
        _DISK_LOADED_FP = None
        _DRIVER_VERSIONS_CACHE = None
        _DISK_ENCODER_CACHE.clear()
        _DISK_VAAPI_CACHE.clear()


def vaapi_software_encoder(codec: str) -> str | None:
    """Return the same video codec's software encoder for a VAAPI preset."""
    return _VAAPI_CODECS.get(codec)


def vaapi_device(codec: str, ffmpeg_exe: str = "ffmpeg") -> str | None:
    """Select a Linux render node that can encode this codec."""
    if not sys.platform.startswith("linux") or codec not in _VAAPI_CODECS:
        return None
    executable = shutil.which(ffmpeg_exe)
    return _probe_vaapi_device(os.path.realpath(executable), codec) if executable else None


@functools.lru_cache(maxsize=None)
def _probe_vaapi_device(executable: str, codec: str) -> str | None:
    fp = _ensure_disk_cache_loaded()
    cache_key = f"{executable}:{codec}"
    if not _cache_disabled():
        with _CACHE_LOCK:
            if cache_key in _DISK_VAAPI_CACHE:
                return _DISK_VAAPI_CACHE[cache_key]

    found: str | None = None
    for device in sorted(glob.glob("/dev/dri/renderD*")):
        cmd = [
            executable, "-v", "error", "-vaapi_device", device,
            "-f", "lavfi", "-i", "color=black:s=640x480:r=30",
            "-vf", "format=nv12,hwupload", "-frames:v", "1",
            "-c:v", codec, "-b:v", "1M", "-f", "null", "-",
        ]
        try:
            result = subprocess.run(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5,
            )
        except (OSError, subprocess.TimeoutExpired):
            continue
        if result.returncode == 0:
            found = device
            break

    with _CACHE_LOCK:
        _DISK_VAAPI_CACHE[cache_key] = found
        _save_disk_cache_locked(fp)
    return found


@functools.lru_cache(maxsize=None)
def _encoder_works(test_code):
    """Try encoding a single black frame with test_code. True if ffmpeg accepts it.

    Cached per session and in capabilities_cache.json: callers sit on UI paths
    (startup, queue add, settings snapshot) and uncached probes spawn ffmpeg.
    """
    if test_code in _VAAPI_CODECS:
        return vaapi_device(test_code) is not None
    fp = _ensure_disk_cache_loaded()
    if not _cache_disabled():
        with _CACHE_LOCK:
            if test_code in _DISK_ENCODER_CACHE:
                return _DISK_ENCODER_CACHE[test_code]

    cmd = [
        "ffmpeg", "-y", "-f", "lavfi", "-i", "color=black:s=640x480:r=1",
        "-frames:v", "1", "-pix_fmt", "yuv420p", "-c:v", test_code,
    ]
    if "nvenc" in test_code:
        cmd += ["-preset", "p1"]
    elif "qsv" in test_code:
        cmd += ["-preset", "veryfast"]
    elif "amf" in test_code:
        cmd += ["-quality", "speed"]
    elif test_code == "libvpx-vp9":
        cmd += ["-b:v", "1M"]
    elif test_code == "libsvtav1":
        cmd += ["-preset", "10"]
    cmd += ["-f", "null", "-"]
    try:
        result = subprocess.run(cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=_NO_WINDOW)
        works = result.returncode == 0
    except OSError:
        works = False

    with _CACHE_LOCK:
        _DISK_ENCODER_CACHE[test_code] = works
        _save_disk_cache_locked(fp)
    return works


def _prewarm_probes(codes: list[str]) -> None:
    """Probe any uncached codecs in parallel on cold start."""
    _ensure_disk_cache_loaded()
    with _CACHE_LOCK:
        missing = [
            c for c in codes
            if c not in _VAAPI_CODECS and (_cache_disabled() or c not in _DISK_ENCODER_CACHE)
        ]
    if len(missing) <= 1:
        for code in missing:
            _encoder_works(code)
        return
    with concurrent.futures.ThreadPoolExecutor(max_workers=min(4, len(missing))) as pool:
        list(pool.map(_encoder_works, missing))


def is_software_encoder(codec: str | None) -> bool:
    """True for CPU / software encoders (never preferred when HW exists)."""
    raw = (codec or "").strip().lower()
    return not raw or raw in _SOFTWARE_CODECS or raw.startswith("lib")


def detect_supported_encoders():
    """Return ``(display_name, codec)`` rows: hardware first, CPU always last.

    Prefer NVENC / AMF / QuickSync whenever the probe succeeds. CPU is only the
    fallback — never the implied default when a GPU encoder is available.
    """
    # Opt out with STEEMPEG_PROBE_HWENC=0 if a throwaway nvenc probe misbehaves
    # with a given driver (rare). Default is on — otherwise Linux only shows CPU.
    if sys.platform != "win32" and os.environ.get("STEEMPEG_PROBE_HWENC", "1") == "0":
        return [_CPU_ENCODER]

    _prewarm_probes([code for _, _, probes in _HW_ENCODERS for code in probes])

    supported = []
    for name, expose, probes in _HW_ENCODERS:
        # Accept H.264 OR HEVC success — some drivers expose only one variant.
        if any(_encoder_works(code) for code in probes):
            supported.append((name, expose))
    if vaapi_device("h264_vaapi") or vaapi_device("hevc_vaapi"):
        supported.append(("VAAPI (Linux GPU)", "h264_vaapi"))

    # Always offer software encode as the last resort.
    supported.append(_CPU_ENCODER)
    return supported


def preferred_encoder_index(encoders: list[tuple[str, str]]) -> int:
    """Index of the first hardware encoder, or CPU if that is all we have."""
    for i, (_name, codec) in enumerate(encoders):
        if not is_software_encoder(codec):
            return i
    return 0


def detect_optional_video_codecs():
    """Return codec labels (AV1, VP9) that this ffmpeg build can encode."""
    _prewarm_probes([code for _, tests in _OPTIONAL_VIDEO_CODECS for code in tests])
    found = []
    for label, tests in _OPTIONAL_VIDEO_CODECS:
        if any(_encoder_works(code) for code in tests):
            found.append(label)
    return found


def av1_encoder_available() -> bool:
    _prewarm_probes(list(_AV1_CODECS))
    return any(_encoder_works(code) for code in _AV1_CODECS)


def hardware_av1_encoder(base_encoder: str) -> str | None:
    """AV1 encoder for this GPU family, or None when that GPU cannot encode AV1.

    RTX 20 and 30 expose NVENC for H.264 and HEVC but not AV1. AMF and
    QuickSync get the same probe, so an old GPU falls through to libsvtav1.
    """
    base = (base_encoder or "").lower()
    if "nvenc" in base:
        code = "av1_nvenc"
    elif "amf" in base:
        code = "av1_amf"
    elif "qsv" in base:
        code = "av1_qsv"
    elif base.endswith("_vaapi"):
        code = "av1_vaapi"
    else:
        return None
    return code if _encoder_works(code) else None
