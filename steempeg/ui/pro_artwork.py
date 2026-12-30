"""Recolor purple pixels in the original Steempeg artwork."""
from __future__ import annotations

from colorsys import hsv_to_rgb, rgb_to_hsv
from functools import lru_cache
import os
from pathlib import Path
from tempfile import TemporaryDirectory


@lru_cache(maxsize=1)
def _tint_lut(color: str):
    from PIL import ImageFilter

    target = tuple(int(color[i:i + 2], 16) / 255 for i in (1, 3, 5))
    target_hue, target_saturation, target_value = rgb_to_hsv(*target)

    def tint(r: float, g: float, b: float) -> tuple[float, float, float]:
        hue, saturation, value = rgb_to_hsv(r, g, b)
        if not 0.64 <= hue <= 0.86 or saturation < 0.08 or value < 0.20:
            return r, g, b
        # Blend the low-saturation antialiasing at the edge of the ring.
        strength = min(1.0, (saturation - 0.08) / 0.16)
        shade = min(1.0, max(0.0, target_value + (value - 0.906) * 0.55))
        colored = hsv_to_rgb(
            target_hue, min(1.0, saturation * target_saturation / 0.33), shade
        )
        return tuple(src + (dst - src) * strength for src, dst in zip((r, g, b), colored))

    return ImageFilter.Color3DLUT.generate(33, tint)


def save_tinted_artwork(source: str | Path, destination: str | Path, color: str) -> None:
    from PIL import Image

    dest_path = Path(destination)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_name(f".tmp_{os.getpid()}_{dest_path.name}")
    with Image.open(source) as original:
        rgba = original.convert("RGBA")
        result = rgba.convert("RGB").filter(_tint_lut(color))
        result.putalpha(rgba.getchannel("A"))
        save_kwargs = (
            {"sizes": sorted(original.ico.sizes())} if original.format == "ICO" else {}
        )
        try:
            result.save(tmp_path, **save_kwargs)
            os.replace(tmp_path, dest_path)
        except OSError:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            result.save(dest_path, **save_kwargs)


@lru_cache(maxsize=1)
def _temp_artwork_directory() -> TemporaryDirectory:
    # Fallback temp storage if user cache directory cannot be created.
    return TemporaryDirectory(prefix="steempeg-pro-")


def _artwork_directory_path() -> Path:
    try:
        from steempeg.infra.paths import get_save_directory

        base = get_save_directory()
        if base:
            cache_dir = Path(base) / "cache" / "pro_artwork"
            cache_dir.mkdir(parents=True, exist_ok=True)
            return cache_dir
    except OSError:
        pass
    except Exception:
        pass
    return Path(_temp_artwork_directory().name)


def tinted_asset_path(source: str, color: str) -> str:
    path = Path(source)
    try:
        st = path.stat()
        sig = f"{st.st_size:x}_{st.st_mtime_ns:x}"
    except OSError:
        sig = "0"
    destination = _artwork_directory_path() / f"{path.stem}_{color[1:]}_v2_{sig}{path.suffix}"
    try:
        cached_ok = destination.is_file() and destination.stat().st_size > 0
    except OSError:
        cached_ok = False
    if not cached_ok:
        save_tinted_artwork(path, destination, color)
    return str(destination)
