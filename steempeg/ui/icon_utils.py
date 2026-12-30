"""HiDPI-aware pixmaps/icons from bundled Steempeg logo assets."""
from __future__ import annotations

import math
import os
import sys

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QSizePolicy

from steempeg.ui.pro_appearance import themed_asset_path

_LOGO_MASTER_MAX_PX = 256
_LOGO_MASTER_CACHE: dict[str, QPixmap] = {}
_LOGO_SCALED_CACHE: dict[tuple[str, int, int], QPixmap] = {}


def app_window_icon() -> QIcon:
    """Best bundled icon for window chrome and taskbar / dock buttons."""
    # Linux docks (GNOME) often ignore .ico; Windows prefers the multi-size .ico.
    names = ("logo.png", "logo.ico") if sys.platform != "win32" else ("logo.ico", "logo.png")
    for name in names:
        path = themed_asset_path(name)
        if os.path.isfile(path):
            icon = QIcon(path)
            if not icon.isNull():
                if sys.platform != "win32" and path.lower().endswith(".png"):
                    for edge in (16, 24, 32, 48, 64, 128, 256):
                        icon.addFile(path, QSize(edge, edge))
                return icon
    return QIcon()


def configure_title_bar_brand_logo(
    label: QLabel,
    *,
    bar_height: int | None = None,
) -> bool:
    """Size and align the title-bar Steempeg logo (with festive-only lift).

    During the seasonal Christmas/New Year window (Dec 25 - Jan 15), ``logochristmas.png``
    places the Santa hat above the circular coin, so we render slightly larger and shift
    it up inside the title bar so the coin sits level with the stock ``logo.png`` baseline.
    Outside the festive window, exact stock 16x16 placement is preserved.
    """
    from steempeg.ui import design_tokens as tok
    from steempeg.ui.pro_appearance import is_festive_season

    bar = int(bar_height if bar_height is not None else tok.TITLE_BAR_HEIGHT)
    label.setProperty("steempeg_title_bar_logo_bar_h", bar)
    if is_festive_season():
        icon_sz = chrome_icon_slot_size(20, bar_height=bar)
        pixmap = app_logo_pixmap(icon_sz)
        if pixmap is None or pixmap.isNull():
            label.clear()
            return False
        lift = min(4, max(0, bar - icon_sz))
        slot_h = min(bar, icon_sz + lift)
        label.setScaledContents(False)
        label.setFixedSize(icon_sz, slot_h)
        label.setMinimumSize(icon_sz, slot_h)
        label.setMaximumSize(icon_sz, slot_h)
        label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setContentsMargins(0, 0, 0, lift)
        label.setPixmap(pixmap)
        return True

    icon_sz = chrome_icon_slot_size(16, bar_height=bar)
    pixmap = app_logo_pixmap(icon_sz)
    label.setContentsMargins(0, 0, 0, 0)
    if pixmap is None or pixmap.isNull():
        label.clear()
        return False
    apply_square_icon(label, pixmap, icon_sz)
    return True


def refresh_app_logos(main_window) -> QIcon:
    """Refresh the Qt icon and the inline logos on already open windows."""
    app = QApplication.instance()
    icon = app_window_icon()
    main_window.setWindowIcon(icon)
    if app is not None:
        app.setWindowIcon(icon)
        for label in app.allWidgets():
            if isinstance(label, QLabel) and label.objectName() == "SteempegBrandLogo":
                bar_h = label.property("steempeg_title_bar_logo_bar_h")
                if isinstance(bar_h, int) and bar_h > 0:
                    configure_title_bar_brand_logo(label, bar_height=bar_h)
                else:
                    pixmap = app_logo_pixmap(label.width())
                    if pixmap is not None:
                        label.setPixmap(pixmap)
    return icon


def primary_device_pixel_ratio() -> float:
    """Primary screen DPR (1.0 on 100% HD, 1.25/1.5/2.0 on scaled / HiDPI)."""
    app = QGuiApplication.instance()
    if app is None:
        return 1.0
    screen = app.primaryScreen()
    if screen is None:
        return 1.0
    dpr = float(screen.devicePixelRatio())
    return dpr if dpr > 0 else 1.0


# Back-compat alias for older call sites.
_primary_device_pixel_ratio = primary_device_pixel_ratio


def chrome_icon_slot_size(preferred: int = 16, *, bar_height: int | None = None) -> int:
    """Square icon edge that fits inside a title-bar without clipping.

    HD / 100% DPI bars are short (``TITLE_BAR_HEIGHT``); never let the glyph be
    taller than the chrome or sit in a non-square ``QLabel`` slot.
    """
    from steempeg.ui import design_tokens as tok

    bar = int(bar_height if bar_height is not None else tok.TITLE_BAR_HEIGHT)
    # 4px total vertical slack so Soft/Circle antialias is not clipped.
    cap = max(12, bar - 4)
    return max(12, min(int(preferred), cap))


def square_fit_pixmap(
    source: QPixmap,
    logical_size: int,
    *,
    dpr: float | None = None,
) -> QPixmap:
    """KeepAspectRatio-fit ``source`` into a transparent ``logical_size`` square.

    Never stretches. Non-square assets (e.g. steamdeck.png) are letterboxed.
    Output buffer is ``round(logical_size * dpr)`` device pixels with DPR set so
    QLabel paints at the intended logical size on HiDPI and 100% HD alike.
    """
    size = max(1, int(logical_size))
    if dpr is None:
        dpr = _primary_device_pixel_ratio()
    eff_dpr = float(dpr) if dpr and dpr > 0 else 1.0
    # Use an integer supersampling ratio >= 2x so `phys / buf_dpr == size`
    # exactly even at fractional scales (e.g. 110% / 120% Qt Live), preventing
    # 16.36px rounding overflow that clipped 1px inside a 16x16 QLabel.
    buf_dpr = max(2, int(math.ceil(eff_dpr)))
    phys = size * buf_dpr

    out = QPixmap(phys, phys)
    out.fill(Qt.GlobalColor.transparent)
    if source is None or source.isNull():
        out.setDevicePixelRatio(float(buf_dpr))
        return out

    # Treat the buffer as raw device pixels regardless of source DPR metadata.
    raw = QPixmap(source)
    raw.setDevicePixelRatio(1.0)
    scaled = raw.scaled(
        phys,
        phys,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    if scaled.isNull():
        out.setDevicePixelRatio(float(buf_dpr))
        return out

    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    x = (phys - scaled.width()) // 2
    y = (phys - scaled.height()) // 2
    painter.drawPixmap(x, y, scaled)
    painter.end()
    out.setDevicePixelRatio(float(buf_dpr))
    return out


def apply_square_icon(
    label: QLabel,
    pixmap: QPixmap | None,
    size: int,
) -> None:
    """Put an icon in a square ``QLabel`` slot — never stretch to a rectangle."""
    edge = max(1, int(size))
    label.setScaledContents(False)
    label.setFixedSize(edge, edge)
    label.setMinimumSize(edge, edge)
    label.setMaximumSize(edge, edge)
    label.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    if pixmap is not None and not pixmap.isNull():
        logical_w = int(round(pixmap.width() / max(float(pixmap.devicePixelRatio()), 1.0)))
        logical_h = int(round(pixmap.height() / max(float(pixmap.devicePixelRatio()), 1.0)))
        if logical_w != edge or logical_h != edge:
            label.setPixmap(square_fit_pixmap(pixmap, edge))
        else:
            label.setPixmap(pixmap)
    else:
        label.clear()


def app_logo_pixmap(size_px: int, *, dpr: float | None = None) -> QPixmap | None:
    """Crisp inline logo for title bars and small chrome affordances."""
    if size_px <= 0:
        return None
    if dpr is None:
        dpr = _primary_device_pixel_ratio()
    eff_dpr = float(dpr) if dpr and dpr > 0 else 1.0
    buf_dpr = max(2, int(math.ceil(eff_dpr)))
    phys = max(1, int(round(size_px * max(2.0, eff_dpr))))

    # Prefer the high-res PNG master so small 16x16 windows .ico frames cannot clip or blur.
    png_path = themed_asset_path("logo.png")
    cache_key = (png_path, int(size_px), buf_dpr)
    cached_scaled = _LOGO_SCALED_CACHE.get(cache_key)
    if cached_scaled is not None:
        return QPixmap(cached_scaled)

    source = _LOGO_MASTER_CACHE.get(png_path)
    if source is None and os.path.isfile(png_path):
        raw = QPixmap(png_path)
        if not raw.isNull():
            if max(raw.width(), raw.height()) > _LOGO_MASTER_MAX_PX:
                raw = raw.scaled(
                    _LOGO_MASTER_MAX_PX,
                    _LOGO_MASTER_MAX_PX,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            _LOGO_MASTER_CACHE[png_path] = raw
            source = raw

    if source is None or source.isNull():
        icon = app_window_icon()
        if not icon.isNull():
            candidate = icon.pixmap(phys, phys)
            if not candidate.isNull():
                candidate.setDevicePixelRatio(1.0)
                source = candidate

    if source is None or source.isNull():
        return None

    fitted = square_fit_pixmap(source, size_px, dpr=eff_dpr)
    if png_path and not fitted.isNull():
        _LOGO_SCALED_CACHE[cache_key] = fitted
        return QPixmap(fitted)
    return fitted
