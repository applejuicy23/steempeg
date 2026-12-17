"""MPV preview downscale presets — playback only, not export."""
from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass

SETTINGS_KEY = "preview_quality"
DEFAULT_QUALITY = "source"
VF_LABEL = "steempeg_preview"

# True decoded height for the current file. video-params/h follows vf and must
# never drive the d3d11vpp factor (that was the flaky compounding bug).
_cached_source_h: int = 0


@dataclass(frozen=True)
class PreviewQualityPreset:
    id: str
    label: str
    max_height: int | None  # None = native source


PRESETS: tuple[PreviewQualityPreset, ...] = (
    PreviewQualityPreset("source", "Source", None),
    PreviewQualityPreset("1080p", "1080p", 1080),
    PreviewQualityPreset("720p", "720p", 720),
    PreviewQualityPreset("480p", "480p", 480),
    PreviewQualityPreset("360p", "360p", 360),
)


def normalize_quality_id(preset_id: str | None) -> str:
    if preset_id:
        for preset in PRESETS:
            if preset.id == preset_id:
                return preset.id
    return DEFAULT_QUALITY


def _preset(preset_id: str) -> PreviewQualityPreset:
    return next((p for p in PRESETS if p.id == preset_id), PRESETS[0])


def reset_source_height_cache() -> None:
    """Call when loading a new clip/file so a prior 1440p cache cannot leak."""
    global _cached_source_h
    _cached_source_h = 0


def _mpv_prop(player, name: str) -> int:
    try:
        if "/" in name:
            get_property = getattr(player, "_get_property", None)
            val = get_property(name) if callable(get_property) else player[name]
        else:
            val = getattr(player, name, None)
            if val is None:
                try:
                    val = player[name]
                except Exception:
                    val = None
        return int(val or 0)
    except Exception:
        return 0


def _dict_height(params) -> int:
    if not isinstance(params, dict):
        return 0
    for key in ("h", "dh", "H", "height"):
        try:
            h = int(params.get(key) or 0)
        except Exception:
            h = 0
        if h > 0:
            return h
    return 0


def decoded_source_height(player) -> int:
    """Height from the decoder — unaffected by vf. Prefer this always."""
    for attr in ("video-dec-params/h", "video-dec-params/dh"):
        h = _mpv_prop(player, attr)
        if h > 0:
            return h
    try:
        h = _dict_height(getattr(player, "video_dec_params", None))
        if h > 0:
            return h
    except Exception:
        pass
    return 0


def _output_height(player) -> int:
    """Post-filter height, falling back to older mpv properties."""
    for attr in ("video-out-params/h", "dheight", "video-params/h", "height"):
        h = _mpv_prop(player, attr)
        if h > 0:
            return h
    try:
        h = _dict_height(getattr(player, "video_out_params", None))
        if h > 0:
            return h
    except Exception:
        pass
    return 0


def _has_preview_vf(player) -> bool:
    try:
        raw = player["vf"]
    except Exception:
        return False
    if not raw:
        return False
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if isinstance(item, dict) and item.get("label") == VF_LABEL:
                return True
            if VF_LABEL in str(item):
                return True
        return False
    return VF_LABEL in str(raw)


def _remember_source_h(h: int) -> int:
    """Keep the largest plausible decode height for this file."""
    global _cached_source_h
    if h <= 0:
        return _cached_source_h
    # Ignore tiny/stale post-filter reads once we know the real source.
    if _cached_source_h > 0 and h < _cached_source_h:
        return _cached_source_h
    _cached_source_h = h
    return _cached_source_h


def resolve_source_height(player) -> int:
    """Stable source height for factor math."""
    dec = decoded_source_height(player)
    if dec > 0:
        return _remember_source_h(dec)
    # Only trust output size when our downscale filter is not in the chain.
    if player and not _has_preview_vf(player):
        out = _output_height(player)
        if out > 0:
            return _remember_source_h(out)
    return _cached_source_h


def source_height(player) -> int:
    return resolve_source_height(player)


def _hw_pixfmt(player) -> str:
    """Current hw/software pixfmt string (e.g. ``cuda``, ``nv12``)."""
    if not player:
        return ""
    for key in (
        "video-params/hw-pixfmt",
        "video-dec-params/hw-pixfmt",
        "video-params/pixelformat",
        "video-dec-params/pixelformat",
    ):
        try:
            val = player[key]
        except Exception:
            val = None
        if val:
            return str(val).strip().lower()
    try:
        params = player["video-params"]
        if isinstance(params, dict):
            for key in ("hw-pixfmt", "pixelformat", "hw_pixfmt"):
                val = params.get(key)
                if val:
                    return str(val).strip().lower()
    except Exception:
        pass
    return ""


def _vf_candidates(src_h: int, max_height: int, *, player=None) -> tuple[str, ...]:
    """Build filter bodies. Windows prefers d3d11vpp; Linux follows live pixfmt.

    Plain ``scale`` on CUDA frames is accepted then disabled by lavfi
    (``Impossible to convert … cuda``) — the picture never changes. Prefer
    ``scale_cuda`` / ``hwdownload`` only when frames are still on the GPU
    (``cuda`` pixfmt). Software decode, VAAPI-copy, and ``auto-copy`` land in
    system memory — use software ``scale`` first (Deck / AMD / Intel / NVIDIA
    software preview).
    """
    out: list[str] = []
    h = int(max_height)
    pix = _hw_pixfmt(player) if player is not None else ""
    cuda = "cuda" in pix or pix in ("cuda", "cuda[nv12]", "cuda[p010]")

    if src_h > max_height and os.name == "nt":
        factor = max_height / float(src_h)
        if 0.0 < factor < 1.0:
            out.append(f"d3d11vpp=scale={factor:.6f}")

    if os.name != "nt":
        sw_scale = (
            f"scale=-2:{h}:flags=lanczos:force_original_aspect_ratio=decrease"
        )
        if cuda:
            # Keep AR + even dims (libx264-style) for CUDA rescale.
            out.append(
                f"scale_cuda=w=-2:h={h}:force_original_aspect_ratio=decrease:"
                f"force_divisible_by=2:interp_algo=lanczos"
            )
            out.append(
                f"scale_cuda=w=-2:h={h}:force_original_aspect_ratio=decrease"
            )
            # Download to system memory, then software scale (works when
            # scale_cuda is missing from a thinner lavf build).
            out.append(
                f"hwdownload,format=nv12,scale=-2:{h}:flags=lanczos:"
                f"force_original_aspect_ratio=decrease"
            )
            out.append(
                f"hwdownload,scale=-2:{h}:flags=lanczos:"
                f"force_original_aspect_ratio=decrease"
            )
            # Last: plain scale on cuda (usually fails — sw-decode hosts).
            out.append(sw_scale)
            out.append(
                f"lavfi=[hwdownload,format=nv12,scale=-2:{h}:"
                f"force_original_aspect_ratio=decrease]"
            )
        else:
            # VAAPI-copy / auto-copy / software / Mesa — already CPU-side.
            out.append(sw_scale)
            out.append(
                f"lavfi=[scale=-2:{h}:force_original_aspect_ratio=decrease]"
            )
    else:
        # Windows software fallbacks after d3d11vpp.
        out.extend(
            (
                f"scale=-2:{h}:flags=lanczos:force_original_aspect_ratio=decrease",
                f"lavfi=[hwdownload,format=nv12,scale=-2:{h}:force_original_aspect_ratio=decrease]",
                f"lavfi=[hwdownload,scale=-2:{h}:force_original_aspect_ratio=decrease]",
            )
        )

    seen: set[str] = set()
    unique: list[str] = []
    for body in out:
        if body not in seen:
            seen.add(body)
            unique.append(body)
    return tuple(unique)


_linux_preview_vf_warmed = False


def warm_linux_preview_scale(player) -> bool:
    """Pay CUDA ``scale_cuda`` lavfi graph init once (call behind open overlay).

    Only when live pixfmt is CUDA (rare with the Linux embed policy — NVIDIA
    Auto uses software decode). Deck / AMD / VAAPI hosts no-op immediately.
    Zero-copy CUDA stalls ~4–5 s on first ``scale_cuda``; warming once keeps
    later quality-gear switches live.
    """
    global _linux_preview_vf_warmed
    if _linux_preview_vf_warmed or not player or os.name == "nt":
        return False
    pix = _hw_pixfmt(player)
    if "cuda" not in (pix or ""):
        # Mesa / software / copy-back — nothing to warm.
        _linux_preview_vf_warmed = True
        return False

    body = (
        "scale_cuda=w=-2:h=720:force_original_aspect_ratio=decrease:"
        "force_divisible_by=2:interp_algo=lanczos"
    )
    tagged = _labeled(body)
    remove_preview_vf(player)
    t0 = time.time()
    if not _try_add_vf(player, tagged):
        _linux_preview_vf_warmed = True
        return False
    deadline = t0 + 6.0
    while time.time() < deadline:
        if _preview_vf_alive(player):
            out_h = _output_height(player)
            if out_h > 0 and out_h <= 800:
                break
        time.sleep(0.05)
    elapsed = time.time() - t0
    remove_preview_vf(player)
    _linux_preview_vf_warmed = True
    logging.info("Linux preview vf warm (scale_cuda) done in %.2fs", elapsed)
    return True


def _labeled(body: str) -> str:
    return f"@{VF_LABEL}:{body}"


def remove_preview_vf(player) -> None:
    if not player or not _has_preview_vf(player):
        return
    for token in (f"@{VF_LABEL}", VF_LABEL):
        try:
            player.command("vf", "remove", token)
        except Exception:
            pass
        try:
            player.command("change-list", "vf", "remove", token)
        except Exception:
            pass
    # Nuclear clear — Steempeg only uses this one user vf for preview quality.
    try:
        if _has_preview_vf(player):
            player["vf"] = ""
    except Exception:
        try:
            player["vf"] = ""
        except Exception:
            pass


def _try_add_vf(player, tagged: str) -> bool:
    try:
        player.command("vf", "add", tagged)
        return True
    except Exception:
        pass
    try:
        player.command("change-list", "vf", "append", tagged)
        return True
    except Exception:
        pass
    try:
        player["vf"] = tagged
        return True
    except Exception:
        return False


def _preview_vf_alive(player) -> bool:
    try:
        raw = player["vf"]
    except Exception:
        return False
    if not raw:
        return False
    if isinstance(raw, (list, tuple)):
        for item in raw:
            if not isinstance(item, dict):
                if VF_LABEL in str(item):
                    return True
                continue
            if item.get("label") == VF_LABEL:
                return bool(item.get("enabled", True))
        return False
    return VF_LABEL in str(raw)


def _preview_downscale_effective(player, *, src_h: int, max_height: int) -> bool:
    """True when the live filter stayed enabled and output height actually dropped.

    CUDA ``scale`` is often listed as enabled for a tick, then lavfi disables it —
    picture never changes. Require a real height drop (or a still-alive non-noop).
    """
    deadline = time.time() + 0.35
    last_out = 0
    while time.time() < deadline:
        if not _preview_vf_alive(player):
            return False
        last_out = _output_height(player)
        if last_out > 0 and last_out <= int(max_height) + 8:
            return True
        if last_out > 0 and src_h > 0 and last_out < src_h - 16:
            return True
        time.sleep(0.025)
    if not _preview_vf_alive(player):
        return False
    # Filter still "alive" but height unchanged → treat as failed (cuda noop).
    if last_out <= 0:
        last_out = _output_height(player)
    if src_h > 0 and last_out >= src_h - 8:
        return False
    return True


def _wait_source_height(player, *, rounds: int = 10) -> int:
    """After vf remove, params can lag one tick — poll before factor math."""
    src_h = 0
    for _ in range(max(1, rounds)):
        src_h = resolve_source_height(player)
        if src_h > 0:
            return src_h
        time.sleep(0.02)
    return src_h


def apply_mpv_preview_quality(player, preset_id: str, *, source_height: int | None = None) -> bool:
    """Swap preview vf live — no file reload, timeline position untouched."""
    if not player:
        return True

    preset = _preset(preset_id)
    remove_preview_vf(player)
    if preset.max_height is None:
        logging.info("Preview quality: Source")
        return True

    src_h = _wait_source_height(player) if source_height is None else source_height
    if not src_h:
        logging.info(
            "Preview quality %s: source height unknown — defer",
            preset_id,
        )
        return False

    if src_h <= preset.max_height:
        logging.info(
            "Preview quality %s: source is %sp (already <= %sp), no downscale",
            preset_id,
            src_h,
            preset.max_height,
        )
        return True

    last_error = ""
    for body in _vf_candidates(src_h, preset.max_height, player=player):
        tagged = _labeled(body)
        remove_preview_vf(player)
        try:
            if not _try_add_vf(player, tagged):
                continue
            if not _preview_downscale_effective(
                player, src_h=src_h, max_height=int(preset.max_height)
            ):
                logging.debug(
                    "Preview quality candidate failed (no visible downscale): %s",
                    tagged,
                )
                remove_preview_vf(player)
                continue
            logging.info(
                "Preview quality %s -> %s (source %sp)",
                preset_id,
                tagged,
                src_h,
            )
            try:
                logging.debug("MPV vf now: %r", player["vf"])
            except Exception:
                pass
            return True
        except Exception as exc:
            last_error = str(exc)
            remove_preview_vf(player)

    logging.warning(
        "Preview quality apply failed (%s): %s — using Source",
        preset_id,
        last_error or "unknown",
    )
    return False


def menu_stylesheet() -> str:
    from steempeg.ui import ui_theme as ut

    return ut.preview_quality_menu_stylesheet()
