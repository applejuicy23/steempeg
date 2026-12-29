"""Application-wide logging: App + FFmpeg log, MPV + PyAV media log, pruning, and crash hook."""
from __future__ import annotations

import logging
import os
import threading
import traceback
from datetime import datetime

LOG_FILE_PREFIXES = ("steempeg_", "mpv_engine_", "mpv_pyav_")
MEDIA_LOGGER_NAME = "steempeg.media"
MEDIA_LOG_ENV_VAR = "STEEMPEG_MEDIA_LOG"

_MEDIA_LOG_LOCK = threading.Lock()
_media_log_file: str | None = None

_MPV_LOG_LEVEL_MAP = {
    "fatal": logging.CRITICAL,
    "error": logging.ERROR,
    "warn": logging.WARNING,
    "warning": logging.WARNING,
    "info": logging.INFO,
    "status": logging.INFO,
    "v": logging.DEBUG,
    "debug": logging.DEBUG,
    "trace": logging.DEBUG,
}


def global_exception_handler(exc_type, exc_value, exc_traceback):
    error_msg = "".join(traceback.format_exception(exc_type, exc_value, exc_traceback))
    print(f"CRITICAL FATAL CRASH:\n{error_msg}")
    try:
        logging.critical(f"UNCAUGHT FATAL ERROR:\n{error_msg}")
    except Exception:  # noqa: BLE001 — last-ditch handler; never mask the crash
        pass


def session_timestamp():
    """Shared stamp for steempeg + mpv_pyav log files in the same run."""
    return datetime.now().strftime("%Y%m%d_%H%M%S")


# Live FFmpeg -loglevel for CLI helpers (updated via settings_prefs.configure_runtime_prefs).
_ffmpeg_cli_level = "error"


def set_ffmpeg_cli_loglevel(level: str | None) -> None:
    global _ffmpeg_cli_level
    text = str(level or "error").strip().lower() or "error"
    _ffmpeg_cli_level = text


def ffmpeg_cli_loglevel() -> str:
    return _ffmpeg_cli_level or "error"


def _media_level_to_python(level: object | None) -> int:
    if isinstance(level, int):
        return level
    name = str(level or "info").strip().lower()
    if name in ("no", "none", "off", "quiet"):
        return logging.CRITICAL + 10
    return _MPV_LOG_LEVEL_MAP.get(name, logging.INFO)


def setup_logging(logs_dir, version_str, session_ts=None, level=None):
    """Configure file logging for App + FFmpeg and return the created log file path.

    *level* may be a ``logging`` int or a name (``debug`` / ``info`` / …).
    Defaults to DEBUG when omitted.
    """
    os.makedirs(logs_dir, exist_ok=True)
    if session_ts is None:
        session_ts = session_timestamp()
    log_filename = os.path.join(logs_dir, f"steempeg_{session_ts}.log")
    if level is None:
        py_level = logging.DEBUG
    elif isinstance(level, int):
        py_level = level
    else:
        name = str(level).strip().lower()
        py_level = {
            "debug": logging.DEBUG,
            "info": logging.INFO,
            "warning": logging.WARNING,
            "warn": logging.WARNING,
            "error": logging.ERROR,
        }.get(name, logging.DEBUG)
    logging.basicConfig(
        filename=log_filename,
        level=py_level,
        format="[%(asctime)s] [%(levelname)s] %(message)s",
        datefmt="%H:%M:%S",
        encoding="utf-8",
        force=True,
    )
    logging.info("=" * 40)
    logging.info(f"STEEMPEG {version_str} RUNNING (APP + FFMPEG)")
    logging.info(f"Session log: {log_filename}")
    logging.info("=" * 40)
    return log_filename


def mpv_log_path(logs_dir, session_ts=None):
    """Return the shared MPV + PyAV media-engine log path for a session."""
    if session_ts is None:
        session_ts = session_timestamp()
    return os.path.join(logs_dir, f"mpv_pyav_{session_ts}.log")


media_log_path = mpv_log_path


def get_media_logger() -> logging.Logger:
    """Return the dedicated logger for MPV + PyAV media-engine events."""
    return logging.getLogger(MEDIA_LOGGER_NAME)


def get_media_log_path() -> str | None:
    """Return the active MPV + PyAV log file path for this process, if configured."""
    return _media_log_file


def set_media_log_level(level: str | None) -> None:
    """Update the MPV + PyAV logger level live."""
    get_media_logger().setLevel(_media_level_to_python(level))


def setup_media_logging(logs_dir, version_str, session_ts=None, level="info") -> str:
    """Configure dedicated MPV + PyAV file logging and expose path to worker subprocesses."""
    global _media_log_file
    os.makedirs(logs_dir, exist_ok=True)
    path = mpv_log_path(logs_dir, session_ts)
    logger = get_media_logger()
    logger.propagate = False
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        try:
            handler.close()
        except OSError:
            pass
    handler = logging.FileHandler(path, mode="a", encoding="utf-8")
    handler.setFormatter(
        logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
    )
    logger.addHandler(handler)
    logger.setLevel(_media_level_to_python(level))
    _media_log_file = path
    os.environ[MEDIA_LOG_ENV_VAR] = path
    logger.info("=" * 40)
    logger.info("STEEMPEG %s MEDIA ENGINE LOG (MPV + PyAV)", version_str)
    logger.info("Session log: %s", path)
    logger.info("=" * 40)
    return path


def make_mpv_log_handler(tag: str = "MPV"):
    """Return a python-mpv ``log_handler`` callback routing messages to ``mpv_pyav_*.log``."""
    safe_tag = (tag or "MPV").strip() or "MPV"

    def _handler(loglevel, component, message):
        try:
            lvl_name = str(loglevel or "info").strip().lower()
            py_level = _MPV_LOG_LEVEL_MAP.get(lvl_name, logging.INFO)
            comp = str(component or "core").strip() or "core"
            text = str(message or "")
            if not text:
                return
            logger = get_media_logger()
            for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
                cleaned = line.rstrip()
                if cleaned:
                    logger.log(py_level, "[%s/%s] %s", safe_tag, comp, cleaned)
        except Exception:  # noqa: BLE001 — never crash MPVEventHandlerThread
            pass

    return _handler


def append_subprocess_media_log(
    log_path: str | None,
    tag: str,
    level: str,
    message: str,
) -> None:
    """Append formatted lines from an isolated PyAV worker process to the media log."""
    if not log_path:
        return
    try:
        stamp = datetime.now().strftime("%H:%M:%S")
        lvl = str(level or "INFO").strip().upper() or "INFO"
        safe_tag = str(tag or "PyAV").strip() or "PyAV"
        text = str(message or "").replace("\r\n", "\n").replace("\r", "\n")
        lines = [line.rstrip() for line in text.split("\n") if line.strip()]
        if not lines:
            return
        block = "".join(f"[{stamp}] [{lvl}] [{safe_tag}] {line}\n" for line in lines)
        with _MEDIA_LOG_LOCK:
            with open(log_path, "a", encoding="utf-8", errors="replace") as fh:
                fh.write(block)
    except OSError:
        pass


def log_startup_environment(
    *,
    mpv_version: str = "",
    display_summary: str = "",
    shell_mode: str = "",
) -> None:
    """Write a copy-paste-ready system & runtime environment block to both session logs."""
    try:
        from steempeg.infra.client_info import collect_startup_env_lines

        lines = collect_startup_env_lines(
            mpv_version=mpv_version,
            display_summary=display_summary,
            shell_mode=shell_mode,
        )
    except Exception:
        logging.debug("Failed to collect startup environment lines", exc_info=True)
        return

    header = "--- SYSTEM ENVIRONMENT ---"
    footer = "--------------------------"
    logging.info(header)
    for line in lines:
        logging.info("%s", line)
    logging.info(footer)

    media_logger = get_media_logger()
    if media_logger.handlers:
        media_logger.info(header)
        for line in lines:
            media_logger.info("%s", line)
        media_logger.info(footer)


def _dir_stats(path):
    """Return (file_count, total_bytes) for files directly under path."""
    if not os.path.isdir(path):
        return 0, 0
    count = 0
    total = 0
    for name in os.listdir(path):
        full = os.path.join(path, name)
        if os.path.isfile(full):
            count += 1
            try:
                total += os.path.getsize(full)
            except OSError:
                pass
    return count, total


def format_bytes(num_bytes):
    if num_bytes >= 1024 * 1024 * 1024:
        return f"{num_bytes / (1024 ** 3):.2f} GB"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 ** 2):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def prune_old_logs(logs_dir, keep_paths=(), max_files=40):
    """Delete oldest log files when the folder grows past max_files."""
    if not os.path.isdir(logs_dir):
        return 0
    keep = {os.path.normcase(os.path.abspath(p)) for p in keep_paths if p}
    candidates = []
    for name in os.listdir(logs_dir):
        if not name.startswith(LOG_FILE_PREFIXES):
            continue
        if not name.endswith(".log"):
            continue
        full = os.path.join(logs_dir, name)
        if not os.path.isfile(full):
            continue
        norm = os.path.normcase(os.path.abspath(full))
        if norm in keep:
            continue
        try:
            candidates.append((os.path.getmtime(full), full))
        except OSError:
            pass
    if len(candidates) <= max_files:
        return 0
    candidates.sort(key=lambda item: item[0])
    to_delete = len(candidates) - max_files
    removed = 0
    for _, path in candidates[:to_delete]:
        try:
            os.remove(path)
            removed += 1
        except OSError:
            pass
    if removed:
        logging.info("Pruned %d old log file(s) from %s", removed, logs_dir)
    return removed


def clear_log_files(logs_dir, keep_paths=()):
    """Remove all steempeg_/mpv_engine_/mpv_pyav_ logs except paths in keep_paths."""
    if not os.path.isdir(logs_dir):
        return 0, 0
    keep = {os.path.normcase(os.path.abspath(p)) for p in keep_paths if p}
    removed = 0
    freed = 0
    for name in os.listdir(logs_dir):
        if not name.startswith(LOG_FILE_PREFIXES):
            continue
        if not name.endswith(".log"):
            continue
        full = os.path.join(logs_dir, name)
        if not os.path.isfile(full):
            continue
        if os.path.normcase(os.path.abspath(full)) in keep:
            continue
        try:
            freed += os.path.getsize(full)
            os.remove(full)
            removed += 1
        except OSError:
            pass
    return removed, freed


def clear_directory_contents(path):
    """Delete every file and subdirectory under path. Returns (removed_count, freed_bytes)."""
    if not os.path.isdir(path):
        return 0, 0
    removed = 0
    freed = 0
    for name in os.listdir(path):
        full = os.path.join(path, name)
        try:
            if os.path.isfile(full) or os.path.islink(full):
                freed += os.path.getsize(full)
                os.remove(full)
                removed += 1
            elif os.path.isdir(full):
                import shutil
                for root, _dirs, files in os.walk(full):
                    for fname in files:
                        fpath = os.path.join(root, fname)
                        try:
                            freed += os.path.getsize(fpath)
                        except OSError:
                            pass
                shutil.rmtree(full)
                removed += 1
        except OSError:
            pass
    return removed, freed


def logs_folder_stats(logs_dir):
    return _dir_stats(logs_dir)


def cache_folder_stats(cache_dir):
    return _dir_stats(cache_dir)
