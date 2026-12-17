"""Shared pixmap/icon loaders for bundled UI assets."""
from __future__ import annotations

from functools import lru_cache

from PySide6.QtGui import QIcon, QPainter, QPainterPath, QPixmap, QColor, QTransform, QImage, QPen
from PySide6.QtCore import QPointF, QRectF, Qt

from steempeg.core.dash.health import WARNING_ICON_FILE, ClipHealth, HEALTH_ICON_FILES
from steempeg.infra.paths import get_resource_path

_ARROW_ROTATIONS = {
    "down": 0,
    "up": 180,
    "left": 90,
    "right": -90,
}


_LOADED_PIXMAP_CACHE: dict[tuple[str, int, float], QPixmap] = {}
# Downscaled <=256px master per asset so multi-size requests (14px / 12px) don't re-decode 5000px PNGs.
_SOURCE_PIXMAP_CACHE: dict[str, QPixmap] = {}
_SOURCE_MASTER_MAX_PX = 256


def _read_source_pixmap(name: str, target_px: int) -> QPixmap:
    """Decode raster assets or rasterize SVGs cleanly into a transparent pixmap."""
    path = get_resource_path(name)
    if name.lower().endswith(".svg"):
        from PySide6.QtSvg import QSvgRenderer

        renderer = QSvgRenderer(path)
        if not renderer.isValid():
            return QPixmap()
        default = renderer.defaultSize()
        base_w = max(1, default.width() if default.isValid() else target_px)
        base_h = max(1, default.height() if default.isValid() else target_px)
        scale = max(1, target_px) / max(base_w, base_h)
        w = max(1, int(round(base_w * scale)))
        h = max(1, int(round(base_h * scale)))
        image = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        painter = QPainter(image)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        renderer.render(painter, QRectF(0.0, 0.0, float(w), float(h)))
        painter.end()
        return QPixmap.fromImage(image)
    return QPixmap(path)


def load_pixmap(name: str, size: int = 16, *, dpr: float | None = None) -> QPixmap:
    """Load a bundled asset into a transparent ``size×size`` pixmap (never stretched).

    Results are cached per name and size: some masters are ~800px PNGs and
    decoding them per row made Update Center take seconds to open.
    """
    if dpr is None:
        from steempeg.ui.icon_utils import primary_device_pixel_ratio

        eff_dpr = max(2.0, primary_device_pixel_ratio())
    else:
        eff_dpr = max(1.0, float(dpr))

    cache_key = (name, int(size), eff_dpr)
    hit = _LOADED_PIXMAP_CACHE.get(cache_key)
    if hit is not None:
        return QPixmap(hit)
    phys_px = int(round(max(1, int(size)) * eff_dpr))
    if phys_px <= _SOURCE_MASTER_MAX_PX:
        pix = _SOURCE_PIXMAP_CACHE.get(name)
        if pix is None:
            raw = _read_source_pixmap(name, _SOURCE_MASTER_MAX_PX)
            if raw.isNull():
                return QPixmap()
            if max(raw.width(), raw.height()) > _SOURCE_MASTER_MAX_PX:
                raw = raw.scaled(
                    _SOURCE_MASTER_MAX_PX,
                    _SOURCE_MASTER_MAX_PX,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            _SOURCE_PIXMAP_CACHE[name] = raw
            pix = raw
    else:
        pix = _read_source_pixmap(name, phys_px)
        if pix.isNull():
            return QPixmap()
    from steempeg.ui.icon_utils import square_fit_pixmap

    fitted = square_fit_pixmap(pix, size, dpr=eff_dpr)
    _LOADED_PIXMAP_CACHE[cache_key] = fitted
    return QPixmap(fitted)


def _icon_from_pixmap(pix: QPixmap) -> QIcon:
    if pix.isNull():
        return QIcon()
    icon = QIcon()
    # Keep icons colored even when actions/widgets are temporarily disabled.
    icon.addPixmap(pix, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(pix, QIcon.Mode.Disabled, QIcon.State.Off)
    icon.addPixmap(pix, QIcon.Mode.Active, QIcon.State.Off)
    icon.addPixmap(pix, QIcon.Mode.Selected, QIcon.State.Off)
    return icon


def _multires_icon(pixmap_at_dpr) -> QIcon:
    """Provide high-resolution samples so Qt downsamples crisply at fractional DPI."""
    icon = QIcon()
    for dpr in (2.0, 3.0):
        pixmap = pixmap_at_dpr(dpr)
        if not pixmap.isNull():
            for mode in (QIcon.Mode.Normal, QIcon.Mode.Disabled, QIcon.Mode.Active, QIcon.Mode.Selected):
                icon.addPixmap(pixmap, mode, QIcon.State.Off)
    return icon


def load_icon(name: str, size: int = 16) -> QIcon:
    return _multires_icon(lambda dpr: load_pixmap(name, size, dpr=dpr))


@lru_cache(maxsize=8)
def eye_off_icon(size: int = 18) -> QIcon:
    """Outline eye with a diagonal slash, matching the Settings rail glyphs."""
    frame = QPixmap(size * 2, size * 2)
    frame.setDevicePixelRatio(2)
    frame.fill(Qt.GlobalColor.transparent)
    with QPainter(frame) as painter:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.scale(size / 24, size / 24)
        painter.setPen(QPen(QColor("#e0e0e0"), 2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        eye = QPainterPath()
        eye.moveTo(9, 5.4)
        eye.cubicTo(14.3, 3.7, 19, 7, 22, 12)
        eye.cubicTo(21.2, 13.3, 20.3, 14.6, 19.2, 15.6)
        eye.moveTo(5.2, 8)
        eye.cubicTo(4, 9.1, 2.9, 10.5, 2, 12)
        eye.cubicTo(5, 17.4, 11, 20.5, 16.2, 18.2)
        painter.drawPath(eye)
        painter.drawLine(QPointF(3, 3), QPointF(21, 21))
    return _icon_from_pixmap(frame)


def arrow_pixmap(size: int = 12, *, direction: str = "down") -> QPixmap:
    """arrow.png points down by default."""
    pix = load_pixmap("arrow.png", size)
    if pix.isNull():
        return pix
    angle = _ARROW_ROTATIONS.get(direction, 0)
    if not angle:
        return pix
    return pix.transformed(QTransform().rotate(angle), Qt.TransformationMode.SmoothTransformation)


def arrow_icon(size: int = 12, *, direction: str = "down") -> QIcon:
    return _icon_from_pixmap(arrow_pixmap(size, direction=direction))


def info_icon(size: int = 14) -> QIcon:
    return load_icon("info.png", size)


# Opaque-crop + tint caches. info.png / update.png are ~400–860px masters;
# Settings alone used to re-scan them per hint (~20×) on the UI thread.
_OPAQUE_RECT_CACHE: dict[tuple[int, int], tuple[int, int, int, int]] = {}
_CROPPED_SQUARE_CACHE: dict[str, QPixmap] = {}
_TINTED_CROP_CACHE: dict[tuple[str, str, int, float], QPixmap] = {}


def _opaque_content_rect(pix: QPixmap, *, alpha_min: int = 24) -> tuple[int, int, int, int]:
    """Tight bbox of non-transparent pixels (x, y, w, h), or full pixmap if empty.

    Scans raw ARGB bytes (not per-pixel QColor) and caches by pixmap cacheKey.
    """
    key = (int(pix.cacheKey()), int(alpha_min))
    hit = _OPAQUE_RECT_CACHE.get(key)
    if hit is not None:
        return hit

    img = pix.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    if w <= 0 or h <= 0:
        return 0, 0, max(w, 0), max(h, 0)

    # Pillow scans the alpha plane in native code. Large transparent PNGs
    # otherwise cost a Python loop per pixel before a dialog can be shown.
    try:
        from PIL import Image

        image = Image.frombytes(
            "RGBA", (w, h), bytes(img.constBits()), "raw", "BGRA", img.bytesPerLine(), 1
        )
        bounds = image.getchannel("A").point(
            [255 if alpha >= alpha_min else 0 for alpha in range(256)]
        ).getbbox()
        if bounds is None:
            result = (0, 0, w, h)
        else:
            left, top, right, bottom = bounds
            result = (left, top, right - left, bottom - top)
        _OPAQUE_RECT_CACHE[key] = result
        return result
    except (ImportError, TypeError, ValueError, BufferError):
        pass

    min_x, min_y, max_x, max_y = w, h, -1, -1
    bpl = img.bytesPerLine()
    # ARGB32 little-endian layout is B,G,R,A — alpha at +3.
    try:
        mv = memoryview(img.constBits()).cast("B")
        for y in range(h):
            row = y * bpl
            for x in range(w):
                if mv[row + x * 4 + 3] >= alpha_min:
                    if x < min_x:
                        min_x = x
                    if y < min_y:
                        min_y = y
                    if x > max_x:
                        max_x = x
                    if y > max_y:
                        max_y = y
    except (TypeError, ValueError, BufferError):
        # Fallback if constBits is not a buffer on this Qt build.
        for y in range(h):
            for x in range(w):
                if img.pixelColor(x, y).alpha() >= alpha_min:
                    if x < min_x:
                        min_x = x
                    if y < min_y:
                        min_y = y
                    if x > max_x:
                        max_x = x
                    if y > max_y:
                        max_y = y

    if max_x < min_x or max_y < min_y:
        result = (0, 0, w, h)
    else:
        result = (min_x, min_y, max_x - min_x + 1, max_y - min_y + 1)
    _OPAQUE_RECT_CACHE[key] = result
    return result


def _cropped_opaque_square(asset_name: str) -> QPixmap:
    """Load ``asset_name``, crop to opaque glyph square once, cache forever."""
    hit = _CROPPED_SQUARE_CACHE.get(asset_name)
    if hit is not None and not hit.isNull():
        return hit

    raw = QPixmap(get_resource_path(asset_name))
    if raw.isNull():
        _CROPPED_SQUARE_CACHE[asset_name] = raw
        return raw

    x, y, bw, bh = _opaque_content_rect(raw)
    side = max(bw, bh, 1)
    cx = x + bw / 2.0
    cy = y + bh / 2.0
    left = int(round(cx - side / 2.0))
    top = int(round(cy - side / 2.0))
    src_x, src_y = max(left, 0), max(top, 0)
    src_w = min(side, raw.width() - src_x)
    src_h = min(side, raw.height() - src_y)
    cropped = QPixmap(side, side)
    cropped.fill(Qt.GlobalColor.transparent)
    painter = QPainter(cropped)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    painter.drawPixmap(src_x - left, src_y - top, raw.copy(src_x, src_y, src_w, src_h))
    painter.end()
    _CROPPED_SQUARE_CACHE[asset_name] = cropped
    return cropped


def _tinted_cropped_asset(
    asset_name: str, color: str | QColor, size: int, *, dpr: float = 1.0
) -> QPixmap:
    """Scale + SourceIn-tint a once-cropped opaque square (cached per color/size)."""
    if isinstance(color, QColor):
        color_key = color.name(QColor.NameFormat.HexArgb)
        fill = color
    else:
        color_key = str(color)
        fill = QColor(color)
    cache_key = (asset_name, color_key, int(size), dpr)
    hit = _TINTED_CROP_CACHE.get(cache_key)
    if hit is not None and not hit.isNull():
        return QPixmap(hit)

    cropped = _cropped_opaque_square(asset_name)
    if cropped.isNull():
        return QPixmap()
    edge = max(1, round(size * dpr))
    scaled = cropped.scaled(
        edge,
        edge,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    out = QPixmap(edge, edge)
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    painter.drawPixmap(0, 0, scaled)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(out.rect(), fill)
    painter.end()
    out.setDevicePixelRatio(dpr)
    _TINTED_CROP_CACHE[cache_key] = out
    return QPixmap(out)


@lru_cache(maxsize=64)
def status_pill_pixmap(name: str, size: int, *, dpr: float, tint: str | None = None) -> QPixmap:
    """Center the visible glyph instead of the original asset's padding."""
    if tint is not None:
        return _tinted_cropped_asset(name, tint, size, dpr=dpr)
    from steempeg.ui.icon_utils import square_fit_pixmap

    return square_fit_pixmap(_cropped_opaque_square(name), size, dpr=dpr)


def title_bar_info_pixmap(color: str | QColor, size: int = 16, *, dpr: float = 1.0) -> QPixmap:
    """Tinted info.png for the title-bar About (i), geometrically centered in ``size``.

    Crops to the opaque ring first so asymmetric PNG padding cannot skew the glyph
    inside the circular hover hitbox. Crop + tint are cached — Settings hints
    used to re-scan the 858px master on every ``_hint`` call.
    """
    return _tinted_cropped_asset("info.png", color, size, dpr=dpr)


def title_bar_info_icons(size: int = 16) -> tuple[QIcon, QIcon]:
    """Idle (soft gray) + hot (near-white) icons for the title-bar About (i)."""
    # Slightly muted vs Steempeg title white — not as gray as TitleBarSubtitle (#858585).
    idle = _multires_icon(lambda dpr: title_bar_info_pixmap("#b8b8b8", size, dpr=dpr))
    hot = _multires_icon(lambda dpr: title_bar_info_pixmap("#e8e8e8", size, dpr=dpr))
    return idle, hot


def title_bar_settings_pixmap(color: str | QColor, size: int = 16, *, dpr: float = 1.0) -> QPixmap:
    """Tinted settings2.png for the title-bar Settings control."""
    return tinted_pixmap("settings2.png", color, size, dpr=dpr)


def title_bar_settings_icons(size: int = 16) -> tuple[QIcon, QIcon]:
    """Idle + hot icons for the title-bar Settings (settings2.png)."""
    idle = _multires_icon(lambda dpr: title_bar_settings_pixmap("#b8b8b8", size, dpr=dpr))
    hot = _multires_icon(lambda dpr: title_bar_settings_pixmap("#e8e8e8", size, dpr=dpr))
    return idle, hot


def title_bar_dev_pixmap(color: str | QColor, size: int = 16, *, dpr: float = 1.0) -> QPixmap:
    """Tinted dev.png (</>) for the portable title-bar Dev control."""
    return tinted_pixmap("dev.png", color, size, dpr=dpr)


def title_bar_dev_icons(size: int = 16) -> tuple[QIcon, QIcon]:
    """Idle + hot icons for the title-bar Dev button."""
    idle = _multires_icon(lambda dpr: title_bar_dev_pixmap("#b8b8b8", size, dpr=dpr))
    hot = _multires_icon(lambda dpr: title_bar_dev_pixmap("#e8e8e8", size, dpr=dpr))
    return idle, hot


def title_bar_kofi_icons(size: int = 16) -> tuple[QIcon, QIcon]:
    """Ko-fi cup mark for the title-bar tip button (brand colours, not tinted)."""
    icon = _multires_icon(lambda dpr: load_pixmap("kofi.png", size, dpr=dpr))
    return icon, icon


def footer_dev_icon(size: int = 16) -> QIcon:
    """White </> for the desktop library-footer Dev button."""
    return _icon_from_pixmap(title_bar_dev_pixmap("#ffffff", size))


# Same cadence as portable title-bar Updates button (_TitleBarUpdateButton).
UPDATE_ARROWS_TICK_MS = 16
UPDATE_ARROWS_DEG_PER_TICK = 7.5  # clockwise (top moves left→right)


def title_bar_update_pixmap(color: str | QColor, size: int = 16, *, dpr: float = 1.0) -> QPixmap:
    """Tinted update.png for the portable title-bar Updates spinner.

    Crops to the opaque glyph and recenters in a square so rotation orbits the
    visual center (source asset is non-square 387×396 with uneven padding).
    """
    return _tinted_cropped_asset("update.png", color, size, dpr=dpr)


def update_arrows_spin_frame(
    color: str | QColor,
    size: int,
    angle: float,
    *,
    glyph_size: int | None = None,
) -> QPixmap:
    """Transparent square with purple-tinted ``update.png`` rotated by ``angle``.

    Orbit math matches the portable title-bar Updates button ``paintEvent``.
    """
    from PySide6.QtCore import QPointF

    sz = max(1, int(size))
    g = max(1, int(glyph_size if glyph_size is not None else sz))
    pix = title_bar_update_pixmap(color, g)
    out = QPixmap(sz, sz)
    out.fill(Qt.GlobalColor.transparent)
    if pix.isNull():
        return out
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    cx = sz * 0.5
    cy = sz * 0.5
    dpr = max(float(pix.devicePixelRatio()), 1.0)
    logical_w = pix.width() / dpr
    logical_h = pix.height() / dpr
    painter.translate(cx, cy)
    painter.rotate(float(angle) % 360.0)
    painter.drawPixmap(QPointF(-logical_w * 0.5, -logical_h * 0.5), pix)
    painter.end()
    return out


# Library Loading / search busy chrome — Gemini-style staggered bounce dots.
LOADING_WAVE_TICK_MS = 80
LOADING_WAVE_PHASE_STEP = 0.38  # rad/tick → ~1.3s full cycle
LOADING_WAVE_DOT_COUNT = 3

# Player-header status glyphs (Rendering cube / Completed check).
_STATUS_GLYPH_CACHE: dict[tuple[str, str, int, float], QPixmap] = {}


def _status_glyph_pixmap(name: str, color: str | QColor, size: int, *, dpr: float = 1.0) -> QPixmap:
    """White-on-black master → tinted glyph (cached). Same pipeline as dash buttons."""
    # Local import — ``_glyph_pixmap_from_bw`` is defined later in this module.
    if isinstance(color, QColor):
        color_key = color.name(QColor.NameFormat.HexArgb)
        fill = color.name(QColor.NameFormat.HexRgb)
    else:
        color_key = str(color)
        fill = str(color)
    edge = max(1, int(size))
    cache_key = (name, color_key, edge, dpr)
    hit = _STATUS_GLYPH_CACHE.get(cache_key)
    if hit is not None and not hit.isNull():
        return QPixmap(hit)
    pix = _glyph_pixmap_from_bw(name, edge, color=fill, dpr=dpr)
    if not pix.isNull():
        _STATUS_GLYPH_CACHE[cache_key] = pix
    return QPixmap(pix)


def completed_status_pixmap(color: str | QColor, size: int = 22) -> QPixmap:
    """Tinted ``completed.png`` for Completed plaques / status badges."""
    return _status_glyph_pixmap("completed.png", color, size)


def completed_badge_icon(color: str | QColor, size: int = 18) -> QIcon:
    """Player-header Completed plaque icon (left of “Completed” text)."""
    return _icon_from_pixmap(completed_status_pixmap(color, size))


def rendering_status_pixmap(color: str | QColor, size: int = 22) -> QPixmap:
    """Tinted static ``rendering.png`` cube for the Rendering plaque."""
    return _status_glyph_pixmap("rendering.png", color, size)


def rendering_badge_icon(color: str | QColor, size: int = 18) -> QIcon:
    """Player-header Rendering plaque icon — static cube only (no orbit/square)."""
    return _icon_from_pixmap(rendering_status_pixmap(color, size))


def paused_status_pixmap(color: str | QColor, size: int = 22) -> QPixmap:
    """Tinted ``pauserender.png`` bars for the Paused plaque (same master as dash Pause)."""
    return _status_glyph_pixmap("pauserender.png", color, size)


def render_status_circle_frame(
    color: str, size: int, state: str, *, scale: float = 1.0, dpr: float = 1.0
) -> QPixmap:
    """Draw the dashboard circle and its symbols in logical pixels."""
    pixels = round(size * dpr)
    frame = QPixmap(pixels, pixels)
    frame.setDevicePixelRatio(dpr)
    frame.fill(Qt.GlobalColor.transparent)
    painter = QPainter(frame)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.translate(size / 2, size / 2)
    painter.scale(size / 24, size / 24)
    radius = 12 * scale
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(color))
    painter.drawEllipse(QPointF(), radius, radius)

    if state == "fixing":
        painter.setPen(QPen(Qt.GlobalColor.black, 2.4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawLine(QPointF(-5.3, 5.3), QPointF(0.8, -0.8))
        jaws = QPainterPath(QPointF(1.0, -5.7))
        jaws.cubicTo(-1.4, -3.7, -1.0, -1.2, 0.9, 0.5)
        jaws.cubicTo(2.6, 2.1, 5.1, 1.1, 5.9, -1.1)
        painter.drawPath(jaws)
    elif state == "paused":
        painter.setBrush(QColor("#1a1a1a"))
        for x in (-4.0, 1.0):
            painter.drawRoundedRect(QRectF(x, -5.0, 3.0, 10.0), 1.5, 1.5)
    elif state in ("preparing", "cancelling", "error"):
        painter.setPen(QPen(Qt.GlobalColor.white, 2.1, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        if state == "error":
            painter.drawLine(QPointF(-3.6, -3.6), QPointF(3.6, 3.6))
            painter.drawLine(QPointF(-3.6, 3.6), QPointF(3.6, -3.6))
        else:
            direction = -1 if state == "cancelling" else 1
            tip = QPointF(direction * 5.0, 0)
            painter.drawLine(QPointF(direction * -5.0, 0), tip)
            painter.drawLine(QPointF(direction * 1.0, -4.0), tip)
            painter.drawLine(tip, QPointF(direction * 1.0, 4.0))

    painter.end()
    return frame


def paused_badge_icon(color: str | QColor, size: int = 18) -> QIcon:
    """Player-header Paused plaque icon (left of “Paused” text)."""
    return _icon_from_pixmap(paused_status_pixmap(color, size))


def error_badge_icon(size: int = 18) -> QIcon:
    """Player-header Error plaque — untinted ``issue.png`` (already yellow triangle)."""
    import os

    from steempeg.infra.paths import get_resource_path

    path = get_resource_path("issue.png")
    if not path or not os.path.isfile(path):
        return QIcon()
    pix = QPixmap(path)
    if pix.isNull():
        return QIcon()
    edge = max(1, int(size))
    if pix.width() != edge or pix.height() != edge:
        pix = pix.scaled(
            edge,
            edge,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
    return _icon_from_pixmap(pix)


def canceled_status_pixmap(color: str | QColor, size: int = 22) -> QPixmap:
    """Tinted ``cancel.png`` X for the Canceled plaque."""
    return _status_glyph_pixmap("cancel.png", color, size)


def canceled_badge_icon(color: str | QColor, size: int = 18) -> QIcon:
    """Player-header Canceled plaque icon (left of “Canceled” text)."""
    return _icon_from_pixmap(canceled_status_pixmap(color, size))


def loading_wave_frame(
    color: str | QColor,
    width: int,
    height: int,
    phase: float,
) -> QPixmap:
    """Transparent badge with three purple dots in a staggered Y/opacity wave."""
    import math

    from PySide6.QtGui import QBrush, QPen

    w = max(1, int(width))
    h = max(1, int(height))
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    base = QColor(color) if not isinstance(color, QColor) else QColor(color)
    if not base.isValid():
        base = QColor("#a871ff")

    # Fit three dots in the badge; leave vertical room for bounce.
    radius = max(2.0, min(w / (LOADING_WAVE_DOT_COUNT * 2.6), h * 0.22))
    gap = radius * 0.9
    span = LOADING_WAVE_DOT_COUNT * (radius * 2) + (LOADING_WAVE_DOT_COUNT - 1) * gap
    start_x = (w - span) * 0.5 + radius
    cy = h * 0.55
    amp = max(1.5, h * 0.18)
    stagger = (2.0 * math.pi) / LOADING_WAVE_DOT_COUNT

    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QPen(Qt.PenStyle.NoPen))
    for i in range(LOADING_WAVE_DOT_COUNT):
        t = float(phase) + i * stagger
        # Half-sine bounce (up only) — Gemini-like pulse.
        lift = max(0.0, math.sin(t))
        opacity = 0.28 + 0.72 * lift
        fill = QColor(base)
        fill.setAlphaF(max(0.0, min(1.0, opacity)))
        painter.setBrush(QBrush(fill))
        x = start_x + i * (radius * 2 + gap)
        y = cy - amp * lift
        painter.drawEllipse(
            int(round(x - radius)),
            int(round(y - radius)),
            int(round(radius * 2)),
            int(round(radius * 2)),
        )
    painter.end()
    return out


def tinted_pixmap(name: str, color: str | QColor, size: int = 16, *, dpr: float = 1.0) -> QPixmap:
    """Recolor a bundled asset (keeps alpha) via SourceIn tint into a square."""
    from steempeg.ui.icon_utils import square_fit_pixmap

    src = QPixmap(get_resource_path(name))
    if src.isNull():
        return QPixmap()
    scaled = square_fit_pixmap(src, size, dpr=dpr)
    out_dpr = max(float(scaled.devicePixelRatio()), 1.0)
    scaled.setDevicePixelRatio(1.0)
    if isinstance(color, str):
        color = QColor(color)
    out = QPixmap(scaled.size())
    out.fill(Qt.GlobalColor.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
    painter.drawPixmap(0, 0, scaled)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(out.rect(), color)
    painter.end()
    out.setDevicePixelRatio(out_dpr)
    return out


def tinted_icon(name: str, color: str | QColor, size: int = 16) -> QIcon:
    return _multires_icon(lambda dpr: tinted_pixmap(name, color, size, dpr=dpr))


def close_clip_icon(size: int = 16) -> QIcon:
    """Red-tinted cancel.png for the player header close chip."""
    return tinted_icon("cancel.png", "#e05555", size)


def add_clip_icon(size: int = 18) -> QIcon:
    """Purple-tinted addclip.png for the portable «Choose a Clip» chip."""
    return tinted_icon("addclip.png", "#d4c8f5", size)


def bold_plus_icon(size: int = 12, color: str | QColor = "#ffcc00") -> QIcon:
    """Plus for chip labels — tight box, glyph ≈ cap-height of bold 13px Q."""
    from PySide6.QtCore import QPointF
    from PySide6.QtGui import QPen

    if isinstance(color, str):
        color = QColor(color)
    dpr = 2.0
    px = max(int(round(size * dpr)), 1)
    pix = QPixmap(px, px)
    pix.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
    # Fill most of the (small) icon box — no empty 18px margins.
    arm = max(size - 2, 8) * dpr
    thickness = max(2.0, size * 0.22) * dpr
    mid = px * 0.5
    mid_y = mid + 0.5 * dpr
    half = arm * 0.5
    pen = QPen(color)
    pen.setWidthF(thickness)
    pen.setCapStyle(Qt.PenCapStyle.FlatCap)
    painter.setPen(pen)
    painter.drawLine(QPointF(mid - half, mid_y), QPointF(mid + half, mid_y))
    painter.drawLine(QPointF(mid, mid_y - half), QPointF(mid, mid_y + half))
    painter.end()
    pix.setDevicePixelRatio(dpr)
    return _icon_from_pixmap(pix)


def queue_chip_icon(size: int = 16, *, color: str = "#ffcc00") -> QIcon:
    """Tinted queue.png for portable queue chips (yellow header / green theatre CTA)."""
    return tinted_icon("queue.png", color, size)


# Library Size picker — density glyphs (1 / 2×2 / 3×3 cells).
# Same BW→tint pipeline as player-header Queue / Rendering / Completed plaques.
CARD_SIZE_GRID_ASSETS: dict[str, str] = {
    "big": "grid_high.png",
    "medium": "grid_mid.png",
    "small": "grid_low.png",
}
# Soft purple — matches addclip / accent plaque language.
CARD_SIZE_GRID_TINT = "#b29ae7"
CARD_SIZE_GRID_TINT_HOT = "#d4c8f5"
VIEW_MODE_LIST_ASSET = "defaultsort.png"


def card_size_grid_pixmap(
    size_key: str,
    size: int = 18,
    *,
    color: str | QColor | None = None,
    dpr: float = 1.0,
) -> QPixmap:
    """BW grid_*.png → tinted glyph (same pipeline as In queue / Rendering plaques)."""
    name = CARD_SIZE_GRID_ASSETS.get(str(size_key or "").strip().lower(), "grid_high.png")
    fill = color if color is not None else CARD_SIZE_GRID_TINT
    return _status_glyph_pixmap(name, fill, size, dpr=dpr)


def card_size_grid_icon(
    size_key: str,
    size: int = 18,
    *,
    color: str | QColor | None = None,
) -> QIcon:
    name = CARD_SIZE_GRID_ASSETS.get(str(size_key or "").strip().lower(), "grid_high.png")
    return _view_mode_icon(name, size, CARD_SIZE_GRID_TINT if color is None else color)


def view_mode_list_pixmap(
    size: int = 18,
    *,
    color: str | QColor | None = None,
    dpr: float = 1.0,
) -> QPixmap:
    """BW defaultsort.png → tinted list glyph for View · List."""
    fill = color if color is not None else CARD_SIZE_GRID_TINT
    return _status_glyph_pixmap(VIEW_MODE_LIST_ASSET, fill, size, dpr=dpr)


def view_mode_list_icon(
    size: int = 18,
    *,
    color: str | QColor | None = None,
) -> QIcon:
    return _view_mode_icon(VIEW_MODE_LIST_ASSET, size, CARD_SIZE_GRID_TINT if color is None else color)


def _view_mode_icon(name: str, size: int, color: str | QColor) -> QIcon:
    return _multires_icon(lambda dpr: _status_glyph_pixmap(name, color, size, dpr=dpr))


@lru_cache(maxsize=128)
def _glyph_pixmap_from_bw(
    name: str, size: int = 16, *, color: str = "#ffffff", dpr: float = 1.0
) -> QPixmap:
    """Black-bg white line art → tinted glyph with alpha (black becomes transparent)."""
    src = QPixmap(get_resource_path(name))
    if src.isNull():
        return QPixmap()
    tint = QColor(color)
    img = src.toImage().convertToFormat(QImage.Format.Format_ARGB32)
    w, h = img.width(), img.height()
    try:
        from PIL import Image, ImageChops

        rgba = Image.frombytes(
            "RGBA", (w, h), bytes(img.constBits()), "raw", "BGRA", img.bytesPerLine(), 1
        )
        red, green, blue, _ = rgba.split()
        alpha = ImageChops.lighter(ImageChops.lighter(red, green), blue)
        tinted = Image.new("RGBA", (w, h), (tint.red(), tint.green(), tint.blue(), 255))
        tinted.putalpha(alpha)
        img = QImage(tinted.tobytes(), w, h, w * 4, QImage.Format.Format_RGBA8888).copy()
    except ImportError:
        for y in range(h):
            for x in range(w):
                c = img.pixelColor(x, y)
                alpha = max(c.red(), c.green(), c.blue())
                img.setPixelColor(x, y, QColor(tint.red(), tint.green(), tint.blue(), alpha))
    pix = QPixmap.fromImage(img)
    from steempeg.ui.icon_utils import square_fit_pixmap

    return square_fit_pixmap(pix, size, dpr=dpr)


@lru_cache(maxsize=64)
def _dash_button_glyph_icon(name: str, size: int = 16) -> QIcon:
    """Enabled = white; disabled = #555555 to match dash ``QPushButton:disabled`` text."""
    normal = _glyph_pixmap_from_bw(name, size, color="#ffffff")
    disabled = _glyph_pixmap_from_bw(name, size, color="#555555")
    if normal.isNull():
        return QIcon()
    icon = QIcon()
    icon.addPixmap(normal, QIcon.Mode.Normal, QIcon.State.Off)
    icon.addPixmap(normal, QIcon.Mode.Active, QIcon.State.Off)
    icon.addPixmap(normal, QIcon.Mode.Selected, QIcon.State.Off)
    icon.addPixmap(
        disabled if not disabled.isNull() else normal,
        QIcon.Mode.Disabled,
        QIcon.State.Off,
    )
    return icon


def start_render_icon(size: int = 16) -> QIcon:
    """Desktop Start Render / Render Queue dash button glyph."""
    return _dash_button_glyph_icon("startrender.png", size)


def pause_render_icon(size: int = 16) -> QIcon:
    """Desktop Pause dash button glyph."""
    return _dash_button_glyph_icon("pauserender.png", size)


def resume_render_icon(size: int = 16) -> QIcon:
    """Desktop Resume dash button glyph."""
    return _dash_button_glyph_icon("play2.png", size)


def cancel_render_icon(size: int = 16) -> QIcon:
    """Desktop Cancel dash button glyph."""
    return _dash_button_glyph_icon("cancelrender.png", size)


def logs_info_icon(size: int = 16) -> QIcon:
    """Desktop Logs dash button glyph."""
    return _dash_button_glyph_icon("logsinfo.png", size)


# Neo settings sidebar + content page-header glyphs (BW white-on-black masters).
# Colorized assets can drop in later without API change — keep filenames stable.
NEO_NAV_ICON_FILES: tuple[str, ...] = (
    "sourceinfo.png",
    "videosettings.png",
    "audiosettings.png",
    "exportsettings.png",
    "presetsettings.png",
)


def _glyph_icon_with_trailing_gap(name: str, size: int, trailing_gap: int) -> QIcon:
    """Dash-style white glyph; optional transparent pad on the right (icon→text gap)."""
    base = _dash_button_glyph_icon(name, size)
    gap = max(0, int(trailing_gap))
    if gap <= 0 or base.isNull():
        return base
    # Enabled + disabled faces so gray-out still matches dash buttons.
    out = QIcon()
    for mode, color in (
        (QIcon.Mode.Normal, "#ffffff"),
        (QIcon.Mode.Active, "#ffffff"),
        (QIcon.Mode.Selected, "#ffffff"),
        (QIcon.Mode.Disabled, "#555555"),
    ):
        glyph = _glyph_pixmap_from_bw(name, size, color=color)
        if glyph.isNull():
            continue
        canvas = QPixmap(size + gap, size)
        canvas.fill(Qt.GlobalColor.transparent)
        painter = QPainter(canvas)
        painter.drawPixmap(0, 0, glyph)
        painter.end()
        out.addPixmap(canvas, mode, QIcon.State.Off)
    return out if not out.isNull() else base


def neo_nav_tab_icon(index: int, size: int = 16, *, trailing_gap: int = 0) -> QIcon:
    """White glyph for neo sidebar tab ``index`` (Source…Presets).

    ``trailing_gap`` adds transparent pixels after the glyph so QPushButton
    icon→label spacing isn't cramped (Qt stylesheets don't expose that gap).
    """
    if index < 0 or index >= len(NEO_NAV_ICON_FILES):
        return QIcon()
    name = NEO_NAV_ICON_FILES[index]
    if trailing_gap > 0:
        return _glyph_icon_with_trailing_gap(name, size, trailing_gap)
    return _dash_button_glyph_icon(name, size)


def neo_page_title_icon(index: int, size: int = 16) -> QIcon:
    """White glyph for neo content page header ``index`` (no trailing gap)."""
    return neo_nav_tab_icon(index, size)


def preview_badge_icon(size: int = 16, *, color: str = "#ffffff") -> QIcon:
    """Desktop player-header Preview chip glyph (``play2.png``)."""
    return _icon_from_pixmap(_glyph_pixmap_from_bw("play2.png", size, color=color))


def loupe_icon(size: int = 16, *, color: str = "#ffffff") -> QIcon:
    """Magnifier for the player-header preview-zoom loupe chip."""
    pix = _glyph_pixmap_from_bw("loupe.png", size, color=color)
    if pix.isNull():
        # Fallback if the asset is missing from a sparse pack.
        return load_icon("loupe.png", size)
    return _icon_from_pixmap(pix)


def preview_settings_icon(size: int = 16) -> QIcon:
    """settings.png for the player header preview-quality chip."""
    return load_icon("settings.png", size)


def playinfo_pixmap(color: str | QColor, size: int = 16) -> QPixmap:
    """Tinted playinfo2.png for the player header Clip info chip."""
    return tinted_pixmap("playinfo2.png", color, size)


def playinfo_icons(size: int = 16) -> tuple[QIcon, QIcon]:
    """Idle (soft gray) + hot (near-white) icons — same tints as title-bar tools."""
    idle = _icon_from_pixmap(playinfo_pixmap("#b8b8b8", size))
    hot = _icon_from_pixmap(playinfo_pixmap("#e8e8e8", size))
    return idle, hot


def playinfo_icon(size: int = 16) -> QIcon:
    """Idle playinfo2.png for the player header Clip info chip."""
    return playinfo_icons(size)[0]


def _cropped_theater_pixmap(closed: bool) -> QPixmap:
    key = bool(closed)
    cached = _THEATER_CROPPED_CACHE.get(key)
    if cached is not None:
        return cached

    name = "theatremodeclosed.png" if key else "theatremode.png"
    path = get_resource_path(name)
    src = QPixmap(path)
    if src.isNull():
        return src

    cropped = src
    try:
        from PIL import Image

        with Image.open(path) as im:
            rgba = im.convert("RGBA")
            bbox = rgba.getchannel("A").point(_THEATER_ALPHA_LUT).getbbox()
        if bbox:
            cropped = src.copy(
                bbox[0], bbox[1], bbox[2] - bbox[0], bbox[3] - bbox[1]
            )
    except Exception:
        cropped = src

    _THEATER_CROPPED_CACHE[key] = cropped
    return cropped


def theater_mode_icon(size: int = 22, *, closed: bool = False) -> QIcon:
    """Theatre chrome icon matched to fullscreen *height*, full plate visible.

    Asset is wider than tall. Scaling into a square with KeepAspectRatio leaves it
    short; Expanding crops the sides. Instead: strip empty padding only, then
    scale so height == ``size`` (same as fullscreen). Width may be a bit wider.
    """
    key = (bool(closed), int(size))
    cached = _THEATER_ICON_CACHE.get(key)
    if cached is not None:
        return cached

    cropped = _cropped_theater_pixmap(bool(closed))
    if cropped.isNull():
        return QIcon()

    cw = max(1, cropped.width())
    ch = max(1, cropped.height())
    out_h = int(size)
    out_w = max(out_h, int(round(cw * (out_h / float(ch)))))
    scaled = cropped.scaled(
        out_w,
        out_h,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    icon = _icon_from_pixmap(scaled)
    _THEATER_ICON_CACHE[key] = icon
    return icon


_THEATER_ALPHA_LUT = [0 if i < 16 else 255 for i in range(256)]
_THEATER_CROPPED_CACHE: dict[bool, QPixmap] = {}
_THEATER_ICON_CACHE: dict[tuple[bool, int], QIcon] = {}


def health_icon(level: ClipHealth, size: int = 16) -> QIcon:
    return load_icon(HEALTH_ICON_FILES.get(level, WARNING_ICON_FILE), size)


def warning_icon(size: int = 16) -> QIcon:
    return load_icon(WARNING_ICON_FILE, size)


def warning_pixmap(size: int = 16) -> QPixmap:
    return load_pixmap(WARNING_ICON_FILE, size)
