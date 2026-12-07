"""Look up Steam game metadata (names, icons) by app id.

Pure functions - no Qt, no caching. Network only; callers handle the cache.
"""
from __future__ import annotations

import glob
import io
import os
import re
import tempfile

import requests
from PIL import Image

from steempeg.core.library_image_quality import IMAGE_QUALITIES, library_image_quality
from steempeg.core.steam_paths import discover_steam_library_roots, get_steam_path

_APPDETAILS_URL = "https://store.steampowered.com/api/appdetails"
_STEAMCMD_INFO_URL = "https://api.steamcmd.net/v1/info/{app_id}"
_BROWSER_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 Chrome/124.0.0.0 Safari/537.36",
}
_ICON_HASH_RE = re.compile(r"^[a-fA-F0-9]{32,40}\.(?:jpg|png|ico)$", re.IGNORECASE)
_ACF_NAME_RE = re.compile(r'"name"\s+"([^"]+)"')
# Overrides where scraping is unreliable.
_ICON_OVERRIDES = {
    "730": "https://shared.fastly.steamstatic.com/community_assets/images/apps/730/8dbc71957312bbd3baea65848b545be9eae2a355.jpg",
}
_CDN_HOSTS = (
    "shared.fastly.steamstatic.com",
    "shared.akamai.steamstatic.com",
    "cdn.cloudflare.steamstatic.com",
)
# App IDs that failed icon download this process — skip re-fetch for every clip.
_FAILED_ICON_DOWNLOADS: set[str] = set()
# Process-local memo for appmanifest lookups (None = miss).
_LOCAL_NAME_MEMO: dict[str, str | None] = {}


def is_unresolved_game_name(name: str | None, app_id: str | None = None) -> bool:
    """True for placeholders like ``App 1517290`` / ``Unknown Game (id)``."""
    text = str(name or "").strip()
    if not text:
        return True
    if text.startswith("App "):
        rest = text[4:].strip()
        if rest.isdigit():
            return True
        if app_id and rest == str(app_id).strip():
            return True
    if text.startswith("Unknown Game ("):
        return True
    return False


def find_local_steam_game_name(app_id, steam_path=None) -> str | None:
    """Read the display name from a local ``appmanifest_<id>.acf``, if installed."""
    app_id = str(app_id).strip()
    if not app_id.isdigit():
        return None
    if app_id in _LOCAL_NAME_MEMO:
        return _LOCAL_NAME_MEMO[app_id]

    name: str | None = None
    for root in discover_steam_library_roots(steam_path):
        manifest = os.path.join(root, "steamapps", f"appmanifest_{app_id}.acf")
        if not os.path.isfile(manifest):
            continue
        try:
            with open(manifest, "r", encoding="utf-8", errors="ignore") as handle:
                text = handle.read(8192)
        except OSError:
            continue
        match = _ACF_NAME_RE.search(text)
        if match:
            candidate = match.group(1).strip()
            if candidate:
                name = candidate
                break

    _LOCAL_NAME_MEMO[app_id] = name
    return name


def fetch_game_name(app_id, timeout=3):
    """Return the game's name from the Steam store API, or None if unavailable."""
    app_id = str(app_id)
    try:
        resp = requests.get(_APPDETAILS_URL, params={"appids": app_id}, timeout=timeout)
        data = resp.json()
        entry = data.get(app_id) if data else None
        if entry and entry.get("success"):
            return entry["data"]["name"]
    except (requests.RequestException, ValueError, KeyError):
        pass
    return None



def _local_icon_paths(app_id, steam_path=None) -> list[str]:
    app_id = str(app_id)
    base = os.path.join(steam_path or get_steam_path(), "appcache", "librarycache", app_id)
    hashed = [
        path for path in sorted(glob.glob(os.path.join(base, "*")))
        if _ICON_HASH_RE.fullmatch(os.path.basename(path)) and os.path.isfile(path)
    ]
    return hashed + sorted(glob.glob(os.path.join(base, "*", "logo.png")))


def find_local_steam_icon(app_id, steam_path=None) -> str | None:
    """Return a bundled local Steam icon, if present."""
    return next(iter(_local_icon_paths(app_id, steam_path)), None)


def _profile_icon_path(cache_dir: str, app_id: str, quality: str) -> str:
    return os.path.join(cache_dir, "game_icons", quality, f"{app_id}.png")


def game_icon_cache_path(cache_dir: str, app_id: str, *, fallback: bool = True) -> str:
    path = _profile_icon_path(cache_dir, app_id, library_image_quality().key)
    if fallback and not os.path.isfile(path):
        legacy = os.path.join(cache_dir, f"{app_id}.jpg")
        if os.path.isfile(legacy):
            return legacy
    return path


def _cdn_icon_urls(app_id: str, icon_hash: str) -> list[str]:
    rel = f"community_assets/images/apps/{app_id}/{icon_hash}.jpg"
    return [f"https://{host}/{rel}" for host in _CDN_HOSTS]


def _is_valid_icon_response(resp: requests.Response) -> bool:
    if not resp.ok:
        return False
    content_type = (resp.headers.get("content-type") or "").lower()
    signatures = (b"\xff\xd8\xff", b"\x00\x00\x01\x00", b"\x89PNG")
    if "image" not in content_type and not resp.content.startswith(signatures):
        return False
    return len(resp.content) > 100


def find_icon_urls(app_id, timeout=7) -> list[str]:
    """Return candidate icon URLs, best first. Does not verify HTTP status."""
    app_id = str(app_id)
    urls: list[str] = []
    seen: set[str] = set()

    def add(url: str | None) -> None:
        if not url or url in seen:
            return
        seen.add(url)
        urls.append(url)

    try:
        resp = requests.get(
            _STEAMCMD_INFO_URL.format(app_id=app_id),
            headers=_BROWSER_HEADERS,
            timeout=timeout,
        )
        if resp.ok:
            common = resp.json().get("data", {}).get(app_id, {}).get("common", {})
            client_icon = common.get("clienticon")
            if client_icon and re.fullmatch(r"[a-fA-F0-9]{32,40}", client_icon):
                add(f"https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/{app_id}/{client_icon}.ico")
                add(f"https://shared.fastly.steamstatic.com/community_assets/images/apps/{app_id}/{client_icon}.ico")
            add(_ICON_OVERRIDES.get(app_id))
            for key in ("clienticon", "icon"):
                icon_hash = common.get(key)
                if icon_hash:
                    for url in _cdn_icon_urls(app_id, icon_hash):
                        add(url)
    except (requests.RequestException, ValueError, TypeError):
        pass

    add(_ICON_OVERRIDES.get(app_id))
    try:
        resp = requests.get(
            f"https://steamcommunity.com/app/{app_id}",
            headers=_BROWSER_HEADERS,
            timeout=5,
        )
        if resp.ok:
            pattern = (
                r"(https://[^\"'<>]*?images/apps/"
                + re.escape(app_id)
                + r"/[a-fA-F0-9]{32,40}\.jpg)"
            )
            for match in re.finditer(pattern, resp.text):
                add(match.group(1))
    except requests.RequestException:
        pass

    return urls


def _decode_icon(source) -> Image.Image | None:
    try:
        with Image.open(source) as image:
            if min(image.size) < 8:
                return None
            if image.format == "ICO":
                image = image.ico.getimage(max(image.ico.sizes()))
            return image.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def download_icon(app_id, cache_dir, timeout=5, *, prefer_network=False, allow_network=True):
    """Cache the best available square Steam icon without enlarging its source."""
    app_id = str(app_id)
    if not app_id.isdigit():
        return False

    quality = library_image_quality()
    edge = quality.icon_edge
    dest_path = game_icon_cache_path(cache_dir, app_id, fallback=False)
    candidates = _local_icon_paths(app_id)
    candidates.extend(_profile_icon_path(cache_dir, app_id, key) for key in IMAGE_QUALITIES)
    candidates.append(os.path.join(cache_dir, f"{app_id}.jpg"))
    best = None
    for path in candidates:
        icon = _decode_icon(path)
        if icon is not None and (best is None or min(icon.size) > min(best.size)):
            best = icon

    if prefer_network:
        _FAILED_ICON_DOWNLOADS.discard(app_id)
    needs_network = prefer_network or best is None or min(best.size) < edge
    if allow_network and needs_network and app_id not in _FAILED_ICON_DOWNLOADS:
        for url in find_icon_urls(app_id, timeout=timeout):
            try:
                resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=timeout)
            except requests.RequestException:
                continue
            if not _is_valid_icon_response(resp):
                continue
            icon = _decode_icon(io.BytesIO(resp.content))
            if icon is not None and (best is None or min(icon.size) >= min(best.size)):
                best = icon
                if min(best.size) >= edge:
                    break
        if best is None:
            _FAILED_ICON_DOWNLOADS.add(app_id)
            return False

    if best is None:
        return False
    # Match the centre crop used by game icon shapes, and preserve transparency.
    width, height = best.size
    side = min(width, height)
    left, top = (width - side) // 2, (height - side) // 2
    best = best.crop((left, top, left + side, top + side))
    best.thumbnail((edge, edge), Image.Resampling.LANCZOS)
    temp_path = None
    try:
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(dest_path), delete=False) as handle:
            temp_path = handle.name
            best.save(handle, format="PNG")
        os.replace(temp_path, dest_path)
        return True
    except OSError:
        return False
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                pass
