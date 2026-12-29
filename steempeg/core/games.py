"""Look up Steam game metadata (names, icons, banners) by app id.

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

from steempeg.core.game_asset_prefs import (
    custom_banner_path,
    custom_icon_path,
    get_game_banner_override,
    get_game_icon_override,
)
from steempeg.core.library_image_quality import (
    IMAGE_QUALITIES,
    library_image_quality,
    normalize_library_image_quality,
)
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
# App IDs that failed icon/banner download this process — skip re-fetch for every clip.
_FAILED_ICON_DOWNLOADS: set[str] = set()
_FAILED_BANNER_DOWNLOADS: set[str] = set()
# Process-local memo for appmanifest and steamcmd common lookups.
_LOCAL_NAME_MEMO: dict[str, str | None] = {}
_STEAMCMD_COMMON_MEMO: dict[str, dict] = {}
_HERO_FILENAMES = (
    "library_hero_2x.jpg",
    "library_hero_2x.png",
    "library_hero.jpg",
    "library_hero.png",
)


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
    librarycache = os.path.join(steam_path or get_steam_path(), "appcache", "librarycache")
    base = os.path.join(librarycache, app_id)
    paths = [
        path for path in sorted(glob.glob(os.path.join(base, "*")))
        if _ICON_HASH_RE.fullmatch(os.path.basename(path)) and os.path.isfile(path)
    ]
    for legacy_name in (f"{app_id}_icon.jpg", f"{app_id}_icon.png"):
        legacy = os.path.join(librarycache, legacy_name)
        if os.path.isfile(legacy) and legacy not in paths:
            paths.append(legacy)
    return paths


def find_local_steam_icon(app_id, steam_path=None) -> str | None:
    """Return a bundled local Steam icon, if present."""
    return next(iter(_local_icon_paths(app_id, steam_path)), None)


def _profile_icon_path(cache_dir: str, app_id: str, quality: str) -> str:
    return os.path.join(cache_dir, "game_icons", quality, f"{app_id}.png")


def icon_path_for_quality(cache_dir: str, app_id: str, quality: str) -> str:
    """Return the cached icon path for a specific tier (``low``/``medium``/``high``/``custom``)."""
    q = str(quality or "").strip().lower()
    if q == "custom":
        return custom_icon_path(cache_dir, app_id)
    return _profile_icon_path(cache_dir, str(app_id).strip(), normalize_library_image_quality(q))


def game_icon_cache_path(
    cache_dir: str,
    app_id: str,
    *,
    fallback: bool = True,
    quality: str | None = None,
) -> str:
    """Return cached icon path honoring per-game overrides unless *quality* is explicit."""
    aid = str(app_id).strip()
    if quality is not None:
        return icon_path_for_quality(cache_dir, aid, quality)
    override = get_game_icon_override(cache_dir, aid)
    if override != "auto":
        override_path = icon_path_for_quality(cache_dir, aid, override)
        if os.path.isfile(override_path) or not fallback:
            return override_path
    path = _profile_icon_path(cache_dir, aid, library_image_quality().key)
    if fallback and not os.path.isfile(path):
        legacy = os.path.join(cache_dir, f"{aid}.jpg")
        if os.path.isfile(legacy):
            return legacy
    return path


def _fetch_steamcmd_common(app_id: str, timeout: int = 7, *, force: bool = False) -> dict:
    """Fetch and memoize SteamCMD ``common`` metadata for an app id."""
    app_id = str(app_id)
    if not force and app_id in _STEAMCMD_COMMON_MEMO:
        return _STEAMCMD_COMMON_MEMO[app_id]
    try:
        resp = requests.get(
            _STEAMCMD_INFO_URL.format(app_id=app_id),
            headers=_BROWSER_HEADERS,
            timeout=timeout,
        )
        if resp.ok:
            common = resp.json().get("data", {}).get(app_id, {}).get("common") or {}
            if isinstance(common, dict):
                _STEAMCMD_COMMON_MEMO[app_id] = common
                return common
    except (requests.RequestException, ValueError, TypeError):
        pass
    return _STEAMCMD_COMMON_MEMO.get(app_id, {})


def _cdn_icon_urls(app_id: str, icon_hash: str) -> list[str]:
    rel = f"community_assets/images/apps/{app_id}/{icon_hash}.jpg"
    return [f"https://{host}/{rel}" for host in _CDN_HOSTS]


def _is_valid_image_response(resp: requests.Response) -> bool:
    if not resp.ok:
        return False
    content_type = (resp.headers.get("content-type") or "").lower()
    signatures = (b"\xff\xd8\xff", b"\x00\x00\x01\x00", b"\x89PNG", b"RIFF")
    if "image" not in content_type and not resp.content.startswith(signatures):
        return False
    return len(resp.content) > 100


def find_icon_urls(app_id, timeout=7, *, force_info: bool = False) -> list[str]:
    """Return candidate icon URLs, best first. Does not verify HTTP status."""
    app_id = str(app_id)
    urls: list[str] = []
    seen: set[str] = set()

    def add(url: str | None) -> None:
        if not url or url in seen:
            return
        seen.add(url)
        urls.append(url)

    common = _fetch_steamcmd_common(app_id, timeout=timeout, force=force_info)
    client_icon = common.get("clienticon")
    if client_icon and re.fullmatch(r"[a-fA-F0-9]{32,40}", str(client_icon)):
        add(f"https://shared.fastly.steamstatic.com/community_assets/images/apps/{app_id}/{client_icon}.ico")
        add(f"https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/{app_id}/{client_icon}.ico")
    add(_ICON_OVERRIDES.get(app_id))
    for key in ("clienticon", "icon"):
        icon_hash = common.get(key)
        if icon_hash:
            for url in _cdn_icon_urls(app_id, str(icon_hash)):
                add(url)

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
            if image.format == "ICO":
                image = image.ico.getimage(max(image.ico.sizes()))
            width, height = image.size
            if min(width, height) < 8 or max(width, height) > min(width, height) * 1.35:
                return None
            return image.convert("RGBA")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def _atomic_save_image(image: Image.Image, dest_path: str, **save_kwargs) -> bool:
    temp_path = None
    try:
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=os.path.dirname(dest_path), delete=False) as handle:
            temp_path = handle.name
            image.save(handle, **save_kwargs)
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


def download_icon_for_quality(
    app_id,
    cache_dir,
    quality_key: str,
    *,
    timeout=5,
    prefer_network=False,
    allow_network=True,
):
    """Cache the square Steam icon for an explicit quality tier without mutating global state."""
    app_id = str(app_id)
    if not app_id.isdigit():
        return False

    q_key = normalize_library_image_quality(quality_key)
    quality = IMAGE_QUALITIES[q_key]
    edge = quality.icon_edge
    dest_path = icon_path_for_quality(cache_dir, app_id, q_key)
    local_candidates = _local_icon_paths(app_id)
    candidates = list(local_candidates)
    if not prefer_network:
        if q_key == "low" and local_candidates:
            # Keep Low faithful to the real original local Steam icon.
            pass
        else:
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
        net_best = None
        for url in find_icon_urls(app_id, timeout=timeout, force_info=prefer_network):
            try:
                resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=timeout)
            except requests.RequestException:
                continue
            if not _is_valid_image_response(resp):
                continue
            icon = _decode_icon(io.BytesIO(resp.content))
            if icon is not None and (net_best is None or min(icon.size) >= min(net_best.size)):
                net_best = icon
                if min(net_best.size) >= edge:
                    break
        if net_best is not None and (prefer_network or best is None or min(net_best.size) >= min(best.size)):
            best = net_best
        elif best is None:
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
    return _atomic_save_image(best, dest_path, format="PNG")


def download_icon(app_id, cache_dir, timeout=5, *, prefer_network=False, allow_network=True):
    """Cache the best available square Steam icon without enlarging its source."""
    return download_icon_for_quality(
        app_id,
        cache_dir,
        library_image_quality().key,
        timeout=timeout,
        prefer_network=prefer_network,
        allow_network=allow_network,
    )


def _local_banner_paths(app_id, steam_path=None) -> list[str]:
    """Return local Steam ``library_hero`` candidates (2x first, never blur/logo)."""
    app_id = str(app_id)
    librarycache = os.path.join(steam_path or get_steam_path(), "appcache", "librarycache")
    base = os.path.join(librarycache, app_id)
    paths: list[str] = []
    seen: set[str] = set()

    def add(path: str) -> None:
        norm = os.path.normcase(os.path.abspath(path))
        if norm not in seen and os.path.isfile(path):
            seen.add(norm)
            paths.append(path)

    for filename in _HERO_FILENAMES:
        add(os.path.join(base, filename))
        for match in sorted(glob.glob(os.path.join(base, "*", filename))):
            add(match)
    for legacy_name in (f"{app_id}_library_hero.jpg", f"{app_id}_library_hero.png"):
        add(os.path.join(librarycache, legacy_name))
    return paths


def find_local_steam_banner(app_id, steam_path=None) -> str | None:
    """Return a bundled local Steam ``library_hero`` banner, if present."""
    return next(iter(_local_banner_paths(app_id, steam_path)), None)


def _profile_banner_path(cache_dir: str, app_id: str, quality: str) -> str:
    return os.path.join(cache_dir, "game_banners", quality, f"{app_id}.jpg")


def banner_path_for_quality(cache_dir: str, app_id: str, quality: str) -> str:
    """Return cached banner path for a specific tier (``low``/``medium``/``high``/``custom``)."""
    q = str(quality or "").strip().lower()
    if q == "custom":
        return custom_banner_path(cache_dir, app_id)
    return _profile_banner_path(cache_dir, str(app_id).strip(), normalize_library_image_quality(q))


def game_banner_cache_path(
    cache_dir: str,
    app_id: str,
    *,
    fallback: bool = True,
    quality: str | None = None,
) -> str:
    """Return cached banner path honoring per-game overrides unless *quality* is explicit."""
    aid = str(app_id).strip()
    if quality is not None:
        return banner_path_for_quality(cache_dir, aid, quality)
    override = get_game_banner_override(cache_dir, aid)
    if override != "auto":
        override_path = banner_path_for_quality(cache_dir, aid, override)
        if os.path.isfile(override_path) or not fallback:
            return override_path
    active_key = library_image_quality().key
    path = _profile_banner_path(cache_dir, aid, active_key)
    if fallback and not os.path.isfile(path):
        for key in IMAGE_QUALITIES:
            if key == active_key:
                continue
            alt = _profile_banner_path(cache_dir, aid, key)
            if os.path.isfile(alt):
                return alt
    return path


def _extract_hero_rel_paths(hero_meta: dict, *, high_res_first: bool) -> list[str]:
    if not isinstance(hero_meta, dict):
        return []
    rel_paths: list[str] = []
    seen: set[str] = set()
    tier_keys = ("image2x", "image") if high_res_first else ("image", "image2x")
    for tier in tier_keys:
        block = hero_meta.get(tier)
        if isinstance(block, str):
            candidates = [block]
        elif isinstance(block, dict):
            candidates = []
            if isinstance(block.get("english"), str):
                candidates.append(block["english"])
            for val in block.values():
                if isinstance(val, str):
                    candidates.append(val)
        else:
            continue
        for rel in candidates:
            cleaned = rel.strip().lstrip("/")
            if cleaned and cleaned not in seen:
                seen.add(cleaned)
                rel_paths.append(cleaned)
    return rel_paths


def find_banner_urls(app_id, timeout=7, *, force_info: bool = False) -> list[str]:
    """Return candidate Steam ``library_hero`` URLs, best first."""
    app_id = str(app_id)
    urls: list[str] = []
    seen: set[str] = set()

    def add(url: str | None) -> None:
        if not url or url in seen:
            return
        seen.add(url)
        urls.append(url)

    high_res_first = library_image_quality().key == "high"
    common = _fetch_steamcmd_common(app_id, timeout=timeout, force=force_info)
    assets_full = common.get("library_assets_full") if isinstance(common, dict) else None
    hero_meta = assets_full.get("library_hero") if isinstance(assets_full, dict) else None

    for rel in _extract_hero_rel_paths(hero_meta or {}, high_res_first=high_res_first):
        for host in _CDN_HOSTS:
            add(f"https://{host}/store_item_assets/steam/apps/{app_id}/{rel}")

    fallback_files = (
        ("library_hero_2x.jpg", "library_hero.jpg")
        if high_res_first
        else ("library_hero.jpg", "library_hero_2x.jpg")
    )
    for filename in fallback_files:
        for host in _CDN_HOSTS:
            add(f"https://{host}/store_item_assets/steam/apps/{app_id}/{filename}")

    return urls


def _decode_banner(source) -> Image.Image | None:
    try:
        with Image.open(source) as image:
            width, height = image.size
            if width < 200 or height < 80 or width <= height:
                return None
            return image.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None


def download_banner_for_quality(
    app_id,
    cache_dir,
    quality_key: str,
    *,
    timeout=6,
    prefer_network=False,
    allow_network=True,
) -> bool:
    """Cache the Steam ``library_hero`` banner for an explicit quality tier."""
    app_id = str(app_id)
    if not app_id.isdigit():
        return False

    q_key = normalize_library_image_quality(quality_key)
    quality = IMAGE_QUALITIES[q_key]
    target_w, target_h = quality.banner_width, quality.banner_height
    dest_path = banner_path_for_quality(cache_dir, app_id, q_key)

    candidates = _local_banner_paths(app_id)
    if not prefer_network:
        candidates.extend(_profile_banner_path(cache_dir, app_id, key) for key in IMAGE_QUALITIES)

    best = None
    for path in candidates:
        banner = _decode_banner(path)
        if banner is not None and (best is None or banner.size[0] > best.size[0]):
            best = banner

    if prefer_network:
        _FAILED_BANNER_DOWNLOADS.discard(app_id)
    needs_network = prefer_network or best is None or best.size[0] < target_w
    if allow_network and needs_network and app_id not in _FAILED_BANNER_DOWNLOADS:
        net_best = None
        for url in find_banner_urls(app_id, timeout=timeout, force_info=prefer_network):
            try:
                resp = requests.get(url, headers=_BROWSER_HEADERS, timeout=timeout)
            except requests.RequestException:
                continue
            if not _is_valid_image_response(resp):
                continue
            banner = _decode_banner(io.BytesIO(resp.content))
            if banner is not None and (net_best is None or banner.size[0] >= net_best.size[0]):
                net_best = banner
                if net_best.size[0] >= target_w:
                    break
        if net_best is not None and (prefer_network or best is None or net_best.size[0] >= best.size[0]):
            best = net_best
        elif best is None:
            _FAILED_BANNER_DOWNLOADS.add(app_id)
            return False

    if best is None:
        return False
    best.thumbnail((target_w, target_h), Image.Resampling.LANCZOS)
    return _atomic_save_image(
        best,
        dest_path,
        format="JPEG",
        quality=quality.banner_jpeg_quality,
        optimize=True,
    )


def download_banner(app_id, cache_dir, timeout=6, *, prefer_network=False, allow_network=True) -> bool:
    """Cache the best available Steam ``library_hero`` banner scaled for the active quality."""
    return download_banner_for_quality(
        app_id,
        cache_dir,
        library_image_quality().key,
        timeout=timeout,
        prefer_network=prefer_network,
        allow_network=allow_network,
    )
