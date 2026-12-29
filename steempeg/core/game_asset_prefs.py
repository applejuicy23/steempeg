"""Per-game icon and banner quality override persistence and custom image import.

Pure Python + Pillow (no Qt). Overrides live in ``cache/game_asset_overrides.json``
and are memoized per cache directory so ClipCard rendering performs zero disk I/O
after the first read.
"""
from __future__ import annotations

import json
import os
import tempfile

from PIL import Image

OVERRIDES_FILENAME = "game_asset_overrides.json"
VALID_ASSET_MODES = ("auto", "low", "medium", "high", "custom")

_CACHE: dict[str, dict[str, dict[str, str]]] = {}


def _cache_key(cache_dir: str) -> str:
    return os.path.normcase(os.path.abspath(cache_dir))


def _overrides_path(cache_dir: str) -> str:
    return os.path.join(cache_dir, OVERRIDES_FILENAME)


def normalize_asset_mode(value: object | None) -> str:
    """Normalize an icon/banner override mode to one of ``VALID_ASSET_MODES``."""
    text = str(value or "").strip().lower()
    if text in VALID_ASSET_MODES:
        return text
    return "auto"


def load_game_asset_overrides(cache_dir: str) -> dict[str, dict[str, str]]:
    """Return ``{app_id: {"icon": mode, "banner": mode}}`` from cache (memoized)."""
    if not cache_dir:
        return {}
    key = _cache_key(cache_dir)
    if key in _CACHE:
        return _CACHE[key]
    path = _overrides_path(cache_dir)
    data: dict[str, dict[str, str]] = {}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
            if isinstance(raw, dict):
                for app_id, entry in raw.items():
                    aid = str(app_id).strip()
                    if not aid or not isinstance(entry, dict):
                        continue
                    icon_mode = normalize_asset_mode(entry.get("icon"))
                    banner_mode = normalize_asset_mode(entry.get("banner"))
                    if icon_mode != "auto" or banner_mode != "auto":
                        data[aid] = {"icon": icon_mode, "banner": banner_mode}
        except (OSError, ValueError, TypeError):
            data = {}
    _CACHE[key] = data
    return data


def save_game_asset_overrides(cache_dir: str, data: dict[str, dict[str, str]]) -> None:
    """Persist normalized overrides atomically and update the in-process memo."""
    if not cache_dir:
        return
    cleaned: dict[str, dict[str, str]] = {}
    for app_id, entry in (data or {}).items():
        aid = str(app_id).strip()
        if not aid or not isinstance(entry, dict):
            continue
        icon_mode = normalize_asset_mode(entry.get("icon"))
        banner_mode = normalize_asset_mode(entry.get("banner"))
        if icon_mode != "auto" or banner_mode != "auto":
            cleaned[aid] = {"icon": icon_mode, "banner": banner_mode}

    os.makedirs(cache_dir, exist_ok=True)
    dest = _overrides_path(cache_dir)
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=cache_dir,
            delete=False,
        ) as handle:
            tmp_path = handle.name
            json.dump(cleaned, handle, indent=2, sort_keys=True)
        os.replace(tmp_path, dest)
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    _CACHE[_cache_key(cache_dir)] = cleaned


def get_game_icon_override(cache_dir: str, app_id: str) -> str:
    """Return the saved icon quality override for *app_id*, or ``'auto'``."""
    entry = load_game_asset_overrides(cache_dir).get(str(app_id).strip())
    return entry.get("icon", "auto") if entry else "auto"


def get_game_banner_override(cache_dir: str, app_id: str) -> str:
    """Return the saved banner quality override for *app_id*, or ``'auto'``."""
    entry = load_game_asset_overrides(cache_dir).get(str(app_id).strip())
    return entry.get("banner", "auto") if entry else "auto"


def set_game_asset_override(
    cache_dir: str,
    app_id: str,
    *,
    icon: str | None = None,
    banner: str | None = None,
) -> dict[str, str]:
    """Update icon and/or banner override for *app_id* and persist to disk."""
    aid = str(app_id).strip()
    if not cache_dir or not aid:
        return {"icon": "auto", "banner": "auto"}
    current = dict(load_game_asset_overrides(cache_dir))
    existing = dict(current.get(aid) or {"icon": "auto", "banner": "auto"})
    if icon is not None:
        existing["icon"] = normalize_asset_mode(icon)
    if banner is not None:
        existing["banner"] = normalize_asset_mode(banner)
    if existing["icon"] == "auto" and existing["banner"] == "auto":
        current.pop(aid, None)
    else:
        current[aid] = existing
    save_game_asset_overrides(cache_dir, current)
    return existing


def reset_all_game_asset_overrides(cache_dir: str) -> None:
    """Clear every per-game icon and banner override back to ``'auto'``."""
    if not cache_dir:
        return
    save_game_asset_overrides(cache_dir, {})


def custom_icon_path(cache_dir: str, app_id: str) -> str:
    """Destination path for a user-supplied custom game icon PNG."""
    return os.path.join(cache_dir, "game_icons", "custom", f"{str(app_id).strip()}.png")


def custom_banner_path(cache_dir: str, app_id: str) -> str:
    """Destination path for a user-supplied custom game banner JPEG."""
    return os.path.join(cache_dir, "game_banners", "custom", f"{str(app_id).strip()}.jpg")


def _atomic_save_pil(image: Image.Image, dest_path: str, **save_kwargs) -> bool:
    tmp_path = None
    try:
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(dest_path), delete=False) as handle:
            tmp_path = handle.name
            image.save(handle, **save_kwargs)
        os.replace(tmp_path, dest_path)
        return True
    except OSError:
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def import_custom_game_icon(cache_dir: str, app_id: str, src_path: str) -> str | None:
    """Center-crop and save a custom icon PNG (<= 256×256) and activate ``'custom'``."""
    aid = str(app_id).strip()
    if not cache_dir or not aid or not src_path or not os.path.isfile(src_path):
        return None
    try:
        with Image.open(src_path) as image:
            if image.format == "ICO":
                image = image.ico.getimage(max(image.ico.sizes()))
            rgba = image.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    w, h = rgba.size
    side = min(w, h)
    if side < 1:
        return None
    left, top = (w - side) // 2, (h - side) // 2
    cropped = rgba.crop((left, top, left + side, top + side))
    cropped.thumbnail((256, 256), Image.Resampling.LANCZOS)
    dest = custom_icon_path(cache_dir, aid)
    if not _atomic_save_pil(cropped, dest, format="PNG"):
        return None
    set_game_asset_override(cache_dir, aid, icon="custom")
    return dest


def import_custom_game_banner(cache_dir: str, app_id: str, src_path: str) -> str | None:
    """Save a custom hero banner JPEG (<= 960×310) and activate ``'custom'``."""
    aid = str(app_id).strip()
    if not cache_dir or not aid or not src_path or not os.path.isfile(src_path):
        return None
    try:
        with Image.open(src_path) as image:
            rgb = image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    rgb.thumbnail((960, 310), Image.Resampling.LANCZOS)
    dest = custom_banner_path(cache_dir, aid)
    if not _atomic_save_pil(rgb, dest, format="JPEG", quality=92, optimize=True):
        return None
    set_game_asset_override(cache_dir, aid, banner="custom")
    return dest
