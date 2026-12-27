"""Authentic minimalist UI previews for Hover RQ, title-bar tools, and Theme."""
from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QWidget

from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.settings_prefs import SHELL_SIDE_QUEUE_LEFT, normalize_shell_side_layout
from steempeg.ui.widgets.clip_card_style_guide import ClipCardStyleCombo

_GUIDE_ASSETS: dict[str, object] | None = None


def _draw_pixmap(painter: QPainter, pix, target: QRectF) -> None:
    """Draws a HiDPI pixmap cleanly into ``target`` logical coordinates."""
    if pix is None or pix.isNull():
        return
    painter.drawPixmap(target, pix, QRectF(pix.rect()))


def _ensure_assets() -> dict[str, object]:
    """Loads and caches real bundled Steempeg icons used across preview guides."""
    global _GUIDE_ASSETS
    if _GUIDE_ASSETS is not None:
        return _GUIDE_ASSETS
    from steempeg.ui.icon_assets import (
        load_pixmap,
        loupe_icon,
        playinfo_pixmap,
        preview_settings_icon,
        tinted_pixmap,
        title_bar_dev_pixmap,
        title_bar_info_pixmap,
        title_bar_settings_pixmap,
        title_bar_update_pixmap,
    )
    from steempeg.ui.icon_utils import app_logo_pixmap
    from steempeg.ui.settings_layouts import stroke_svg_icon

    logo = app_logo_pixmap(14)
    _GUIDE_ASSETS = {
        "logo": logo,
        "info_white": title_bar_info_pixmap("#ffffff", 11, dpr=2.0),
        "settings_white": title_bar_settings_pixmap("#ffffff", 11, dpr=2.0),
        "update_white": title_bar_update_pixmap("#ffffff", 11, dpr=2.0),
        "dev_white": title_bar_dev_pixmap("#ffffff", 11, dpr=2.0),
        "info_muted": title_bar_info_pixmap("#b8b8b8", 10, dpr=2.0),
        "settings_muted": title_bar_settings_pixmap("#b8b8b8", 10, dpr=2.0),
        "update_muted": title_bar_update_pixmap("#b8b8b8", 10, dpr=2.0),
        "dev_muted": title_bar_dev_pixmap("#b8b8b8", 10, dpr=2.0),
        "whats_new": stroke_svg_icon("title_whats_new.svg", "#8c8c96", 10).pixmap(20, 20),
        "bell": stroke_svg_icon("settings_tab_notifications.svg", "#8c8c96", 10).pixmap(20, 20),
        "help": stroke_svg_icon("title_help.svg", "#8c8c96", 10).pixmap(20, 20),
        "kofi": load_pixmap("kofi.png", 10),
        "info_color": load_pixmap("info.png", 11),
        "update_color": load_pixmap("update.png", 11),
        "settings_color": load_pixmap("settings.png", 11),
        "loupe": loupe_icon(9, color="#ffffff").pixmap(18, 18),
        "gear_blue": preview_settings_icon(9).pixmap(18, 18),
        "close_red": tinted_pixmap("cancel.png", "#e05555", 9, dpr=2.0),
        "check_green": load_pixmap("success.png", 8),
        "playinfo": playinfo_pixmap("#c8c8c8", 8),
        "trim": load_pixmap("trim_icon.png", 9),
    }
    return _GUIDE_ASSETS


def _pill(
    painter: QPainter,
    rect: QRectF,
    text: str = "",
    *,
    fill: QColor,
    border: QColor,
    fg: QColor = QColor("#ffffff"),
    font: QFont | None = None,
    radius: float = 4.0,
    border_w: float = 1.0,
) -> None:
    """Draws a rounded pill with optional centered text."""
    painter.setPen(QPen(border, border_w) if border_w > 0 else Qt.PenStyle.NoPen)
    painter.setBrush(fill)
    painter.drawRoundedRect(rect, radius, radius)
    if text:
        if font is not None:
            painter.setFont(font)
        painter.setPen(fg)
        painter.drawText(rect, int(Qt.AlignmentFlag.AlignCenter), text)


def _draw_play_triangle(painter: QPainter, center: QPointF, size: float, color: QColor) -> None:
    tri = QPainterPath()
    cx, cy = center.x() + size * 0.12, center.y()
    tri.moveTo(cx - size * 0.48, cy - size * 0.62)
    tri.lineTo(cx + size * 0.62, cy)
    tri.lineTo(cx - size * 0.48, cy + size * 0.62)
    tri.closeSubpath()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawPath(tri)


def _paint_steempeg_app_layout(
    painter: QPainter,
    width: float,
    height: float,
    palette,
    *,
    accent: QColor,
    queue_left: bool = False,
    docked_queue_w: float = 0.0,
    assets: dict[str, object] | None = None,
) -> tuple[QRectF, QRectF, QRectF | None, float | None]:
    """Draws an authentic minimalist Steempeg window matching the real desktop layout.

    Returns ``(lib_rect, player_col_rect, docked_queue_rect, splitter_x)``.
    """
    if assets is None:
        assets = _ensure_assets()

    outer = QRectF(0.5, 0.5, width - 1.0, height - 1.0)
    outer_path = QPainterPath()
    outer_path.addRoundedRect(outer, 8.0, 8.0)
    painter.save()
    painter.setClipPath(outer_path)
    painter.fillPath(outer_path, QColor(palette.chrome_app_bg))

    # 1. Top Title Bar.
    bar_h = 18.0
    painter.fillRect(QRectF(0.0, 0.0, width, bar_h), QColor(palette.chrome_title_bar))
    painter.setPen(QPen(QColor(palette.border_card), 0.7))
    painter.drawLine(0, int(bar_h), int(width), int(bar_h))

    _draw_pixmap(painter, assets["logo"], QRectF(6.0, 4.0, 10.0, 10.0))
    f_bar = QFont(tok.FONT_FAMILIES[0])
    f_bar.setPixelSize(7)
    f_bar.setWeight(QFont.Weight.Bold)
    painter.setFont(f_bar)
    name_w = painter.fontMetrics().horizontalAdvance("Steempeg")
    painter.setPen(QColor("#e8e8ee"))
    painter.drawText(
        QRectF(19.0, 0.0, name_w + 2.0, bar_h),
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        "Steempeg",
    )
    f_tiny = QFont(tok.FONT_FAMILIES[0])
    f_tiny.setPixelSize(5)
    f_tiny.setWeight(QFont.Weight.Bold)
    pro_x = 19.0 + name_w + 3.0
    _pill(
        painter,
        QRectF(pro_x, 4.5, 16.0, 9.0),
        "PRO",
        fill=QColor("#b82c42"),
        border=QColor("#e0485e"),
        fg=QColor("#ffffff"),
        font=f_tiny,
        radius=2.5,
        border_w=0.6,
    )
    painter.setFont(f_tiny)
    ver_x = pro_x + 19.0
    ver_w = painter.fontMetrics().horizontalAdvance("v64")
    painter.setPen(QColor("#8c8c96"))
    painter.drawText(
        QRectF(ver_x, 0.0, ver_w + 2.0, bar_h),
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        "v64",
    )
    ix = ver_x + ver_w + 5.0
    _draw_pixmap(painter, assets["info_muted"], QRectF(ix, 5.0, 8.0, 8.0))
    sep_x = ix + 11.0
    painter.setPen(QPen(QColor("#3d3d48"), 0.7))
    painter.drawLine(int(sep_x), 5, int(sep_x), 13)
    _draw_pixmap(painter, assets["settings_muted"], QRectF(sep_x + 3.0, 5.0, 8.0, 8.0))
    _draw_pixmap(painter, assets["update_muted"], QRectF(sep_x + 14.0, 5.0, 8.0, 8.0))

    # Right side of title bar.
    rx = width - 9.0
    painter.setPen(Qt.PenStyle.NoPen)
    for color in ("#e05555", "#58c472", "#e5c07b"):
        painter.setBrush(QColor(color))
        painter.drawEllipse(QPointF(rx, bar_h / 2.0), 2.3, 2.3)
        rx -= 8.0
    painter.setPen(QPen(QColor("#3d3d48"), 0.7))
    painter.drawLine(int(rx + 2.0), 5, int(rx + 2.0), 13)
    rx -= 21.0
    _pill(
        painter,
        QRectF(rx, 4.0, 20.0, 10.0),
        "125%",
        fill=QColor(palette.button_secondary_bg),
        border=QColor(palette.button_secondary_border),
        fg=QColor("#d0d0dc"),
        font=f_tiny,
        radius=2.5,
        border_w=0.6,
    )
    rx -= 11.0
    _draw_pixmap(painter, assets["dev_muted"], QRectF(rx, 5.0, 8.0, 8.0))
    for key in ("kofi", "help", "bell", "whats_new"):
        rx -= 10.5
        _draw_pixmap(painter, assets[key], QRectF(rx, 5.0, 8.0, 8.0))

    # Column geometry.
    pad = 5.0
    body_top = bar_h + pad
    body_h = height - body_top - pad
    lib_w = 110.0
    splitter_w = 5.0

    docked_q: QRectF | None = None
    splitter_x: float | None = None
    if docked_queue_w > 0.0:
        if queue_left:
            docked_q = QRectF(pad, body_top, docked_queue_w, body_h)
            splitter_x = docked_q.right() + 2.0
            lib_rect = QRectF(width - pad - lib_w, body_top, lib_w, body_h)
            player_col = QRectF(
                splitter_x + splitter_w + 2.0,
                body_top,
                lib_rect.left() - pad - (splitter_x + splitter_w + 2.0),
                body_h,
            )
        else:
            lib_rect = QRectF(pad, body_top, lib_w, body_h)
            docked_q = QRectF(width - pad - docked_queue_w, body_top, docked_queue_w, body_h)
            splitter_x = docked_q.left() - splitter_w - 2.0
            player_col = QRectF(
                lib_rect.right() + pad,
                body_top,
                splitter_x - 2.0 - (lib_rect.right() + pad),
                body_h,
            )
    elif queue_left:
        lib_rect = QRectF(width - pad - lib_w, body_top, lib_w, body_h)
        player_col = QRectF(pad, body_top, lib_rect.left() - pad * 2.0, body_h)
    else:
        lib_rect = QRectF(pad, body_top, lib_w, body_h)
        player_col = QRectF(
            lib_rect.right() + pad,
            body_top,
            width - pad * 2.0 - lib_rect.right(),
            body_h,
        )

    # 2. Clips Manager Column.
    lx, ly, lw = lib_rect.left(), lib_rect.top(), lib_rect.width()
    tab_h = 13.0
    gap = 4.0
    tw = (lw - 14.0 - gap * 2) / 3.0
    for idx in range(3):
        _pill(
            painter,
            QRectF(lx + idx * (tw + gap), ly, tw, tab_h),
            fill=QColor(palette.bg_library_tab),
            border=accent if idx == 0 else QColor(palette.border_library_tab_idle),
            radius=4.5,
            border_w=0.9,
        )
    _pill(
        painter,
        QRectF(lib_rect.right() - 12.0, ly, 12.0, tab_h),
        "−",
        fill=QColor(palette.bg_library_tab),
        border=QColor(palette.border_library_tab_idle),
        fg=QColor("#b8b8c2"),
        font=f_tiny,
        radius=6.0,
        border_w=0.7,
    )

    tb_y = ly + tab_h + 4.0
    tb_h = 12.0
    _pill(
        painter,
        QRectF(lx, tb_y, lw, tb_h),
        fill=QColor(palette.bg_library_toolbar),
        border=QColor(palette.border_card),
        radius=4.5,
        border_w=0.7,
    )
    painter.setPen(QPen(accent, 0.8))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawRoundedRect(QRectF(lx + 10.0, tb_y + 3.5, 5.0, 5.0), 1.0, 1.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#8e8e9a"))
    painter.drawRoundedRect(QRectF(lx + 18.0, tb_y + 4.5, 16.0, 3.0), 1.0, 1.0)
    _pill(
        painter,
        QRectF(lib_rect.right() - 40.0, tb_y + 2.5, 25.0, 7.0),
        fill=QColor(palette.chrome_app_bg),
        border=QColor(palette.border_card),
        radius=2.0,
        border_w=0.6,
    )
    _pill(
        painter,
        QRectF(lib_rect.right() - 12.0, tb_y + 2.5, 8.0, 7.0),
        fill=QColor(palette.chrome_app_bg),
        border=QColor(palette.border_card),
        radius=2.0,
        border_w=0.6,
    )

    footer_h = 15.0
    grid_top = tb_y + tb_h + 4.0
    grid_h = lib_rect.bottom() - footer_h - 4.0 - grid_top
    grid_rect = QRectF(lx, grid_top, lw, grid_h)
    _pill(
        painter,
        grid_rect,
        fill=QColor(palette.bg_elevated),
        border=QColor(palette.border_panel),
        radius=6.0,
        border_w=0.8,
    )
    # 2x3 ClipCards + scrollbar.
    inner_w = lw - 11.0
    cw = (inner_w - 4.0) / 2.0
    ch = (grid_h - 14.0) / 3.0
    for row in range(3):
        for col in range(2):
            cx = lx + 4.0 + col * (cw + 4.0)
            cy = grid_top + 4.0 + row * (ch + 3.0)
            card = QRectF(cx, cy, cw, ch)
            cpath = QPainterPath()
            cpath.addRoundedRect(card, 3.0, 3.0)
            painter.save()
            painter.setClipPath(cpath)
            painter.fillPath(cpath, QColor(palette.bg_clip_card_plate))
            foot_h = 9.0
            painter.fillRect(
                QRectF(cx, card.bottom() - foot_h, cw, foot_h),
                QColor(palette.bg_clip_card_footer),
            )
            painter.setPen(Qt.PenStyle.NoPen)
            # Tiny game icon + health dot + CLIP chip.
            painter.setBrush(QColor("#695891" if (row, col) != (1, 1) else "#4b4b58"))
            painter.drawRoundedRect(QRectF(cx + 2.5, cy + 2.5, 6.5, 6.5), 1.8, 1.8)
            painter.setBrush(QColor("#4caf50" if (row, col) != (1, 1) else "#d9534f"))
            painter.drawEllipse(QPointF(card.right() - 4.5, cy + 4.5), 1.6, 1.6)
            chip_color = accent if (row, col) != (1, 1) else QColor("#5d354b")
            painter.setBrush(chip_color)
            painter.drawRoundedRect(
                QRectF(card.right() - 12.0, card.bottom() - foot_h - 5.5, 10.0, 4.5),
                1.2,
                1.2,
            )
            # Footer text bars.
            painter.setBrush(QColor("#d4d4dc"))
            painter.drawRoundedRect(QRectF(cx + 2.5, card.bottom() - 5.8, cw * 0.48, 2.0), 0.8, 0.8)
            painter.setBrush(QColor("#828290"))
            painter.drawRoundedRect(
                QRectF(cx + cw * 0.58, card.bottom() - 5.8, cw * 0.34, 2.0),
                0.8,
                0.8,
            )
            painter.restore()
            selected = (row, col) == (0, 1)
            edge_color = accent if selected else QColor(palette.border_card)
            painter.setPen(QPen(edge_color, 1.0 if selected else 0.6))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawPath(cpath)

    # Vertical scrollbar inside library grid.
    sb_x = grid_rect.right() - 4.2
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(palette.border_card))
    painter.drawRoundedRect(QRectF(sb_x, grid_top + 6.0, 2.0, grid_h - 12.0), 1.0, 1.0)
    painter.setBrush(accent)
    painter.drawRoundedRect(QRectF(sb_x, grid_top + 6.0, 2.0, max(12.0, grid_h * 0.30)), 1.0, 1.0)

    # Separate footer bar under library grid.
    foot_rect = QRectF(lx, lib_rect.bottom() - footer_h, lw, footer_h)
    _pill(
        painter,
        foot_rect,
        fill=QColor(palette.bg_elevated),
        border=QColor(palette.border_panel),
        radius=5.0,
        border_w=0.8,
    )
    btn_w = (lw - 10.0) / 2.0
    _pill(
        painter,
        QRectF(lx + 3.5, foot_rect.top() + 3.0, btn_w, footer_h - 6.0),
        fill=QColor(palette.button_secondary_bg),
        border=QColor(palette.button_secondary_border),
        radius=3.0,
        border_w=0.7,
    )
    _pill(
        painter,
        QRectF(lx + 6.5 + btn_w, foot_rect.top() + 3.0, btn_w, footer_h - 6.0),
        fill=QColor(palette.button_secondary_bg),
        border=QColor(palette.button_secondary_border),
        radius=3.0,
        border_w=0.7,
    )

    # 3. Player + Render Dashboard Column.
    px, py, pw = player_col.left(), player_col.top(), player_col.width()
    dash_h = 38.0
    player_h = player_col.height() - dash_h - 5.0
    player_rect = QRectF(px, py, pw, player_h)
    p_path = QPainterPath()
    p_path.addRoundedRect(player_rect, 6.0, 6.0)

    hdr_h = 15.0
    ctrl_h = 16.0
    strip_h = 10.0
    canvas_y = py + hdr_h
    canvas_h = max(24.0, player_h - hdr_h - strip_h - ctrl_h)

    painter.save()
    painter.setClipPath(p_path)
    painter.fillRect(QRectF(px, py, pw, hdr_h), QColor(palette.bg_player_header))
    painter.fillRect(QRectF(px, canvas_y, pw, canvas_h), QColor(palette.chrome_app_bg))
    # Centered 16:9 canvas frame.
    vid_w = min(pw - 2.0, canvas_h * 16.0 / 9.0)
    vid_rect = QRectF(px + (pw - vid_w) / 2.0, canvas_y, vid_w, canvas_h)
    painter.fillRect(vid_rect, QColor(palette.bg_player_canvas))
    _draw_play_triangle(painter, vid_rect.center(), 11.0, QColor("#e6e0f5"))

    # Timeline strip.
    strip_rect = QRectF(px, canvas_y + canvas_h, pw, strip_h)
    painter.fillRect(strip_rect, QColor(palette.bg_timeline_strip))
    track = QRectF(px + 6.0, strip_rect.center().y() - 1.5, max(12.0, pw - 12.0), 3.0)
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#3d3846"))
    painter.drawRoundedRect(track, 1.5, 1.5)
    fill_w = track.width() * 0.68
    painter.setBrush(accent)
    painter.drawRoundedRect(QRectF(track.left(), track.top(), fill_w, 3.0), 1.5, 1.5)
    painter.setBrush(QColor("#f2f2f5"))
    painter.drawRect(QRectF(track.left() + fill_w - 0.8, track.top() - 1.5, 1.6, 6.0))

    # Player controls bar.
    ctrl_rect = QRectF(px, strip_rect.bottom(), pw, ctrl_h)
    painter.fillRect(ctrl_rect, QColor(palette.bg_player_footer))
    ccy = ctrl_rect.center().y()
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(palette.button_secondary_bg))
    painter.drawEllipse(QPointF(px + 10.0, ccy), 3.5, 3.5)
    painter.drawEllipse(QPointF(px + 20.0, ccy), 3.5, 3.5)
    # Center transport: -15, Play, +15.
    pcx = ctrl_rect.center().x()
    painter.setPen(QPen(accent, 0.9))
    painter.setBrush(QColor("#2c2539"))
    painter.drawEllipse(QPointF(pcx - 13.0, ccy), 3.8, 3.8)
    painter.drawEllipse(QPointF(pcx + 13.0, ccy), 3.8, 3.8)
    painter.setBrush(QColor("#e8c8d8"))
    painter.drawEllipse(QPointF(pcx, ccy), 5.3, 5.3)
    _draw_play_triangle(painter, QPointF(pcx, ccy), 3.6, QColor("#241b2e"))
    # Right controls: marker, camera, yellow Trim pill, 2 small squares (avoid +15 overlap).
    if pw > 155.0:
        _pill(
            painter,
            QRectF(player_rect.right() - 40.0, ccy - 3.6, 17.0, 7.2),
            fill=QColor("#998133"),
            border=QColor("#d4af37"),
            radius=3.5,
            border_w=0.6,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(palette.button_secondary_bg))
        painter.drawEllipse(QPointF(player_rect.right() - 47.0, ccy), 2.8, 2.8)
        painter.drawEllipse(QPointF(player_rect.right() - 55.0, ccy), 2.8, 2.8)
        painter.drawRoundedRect(QRectF(player_rect.right() - 19.0, ccy - 3.0, 6.0, 6.0), 1.5, 1.5)
        painter.drawRoundedRect(QRectF(player_rect.right() - 11.0, ccy - 3.0, 6.0, 6.0), 1.5, 1.5)
    elif pw > 118.0:
        _pill(
            painter,
            QRectF(player_rect.right() - 36.0, ccy - 3.4, 15.0, 6.8),
            fill=QColor("#998133"),
            border=QColor("#d4af37"),
            radius=3.2,
            border_w=0.6,
        )
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(palette.button_secondary_bg))
        painter.drawRoundedRect(QRectF(player_rect.right() - 18.0, ccy - 2.8, 5.5, 5.5), 1.3, 1.3)
        painter.drawRoundedRect(QRectF(player_rect.right() - 10.5, ccy - 2.8, 5.5, 5.5), 1.3, 1.3)

    # Player header contents.
    _pill(
        painter,
        QRectF(px + 5.0, py + 3.5, 8.0, 8.0),
        fill=QColor(accent.red(), accent.green(), accent.blue(), 46),
        border=accent,
        radius=2.0,
        border_w=0.6,
    )
    _pill(
        painter,
        QRectF(px + 15.0, py + 3.5, 18.0, 8.0),
        "100%",
        fill=QColor(accent.red(), accent.green(), accent.blue(), 46),
        border=accent,
        fg=QColor("#ffffff"),
        font=f_tiny,
        radius=2.0,
        border_w=0.6,
    )
    if pw > 110.0:
        gcx = player_rect.center().x()
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#7e68b8"))
        painter.drawRoundedRect(QRectF(gcx - 16.0, py + 3.8, 7.5, 7.5), 2.0, 2.0)
        painter.setFont(f_tiny)
        painter.setPen(QColor("#ececf2"))
        painter.drawText(
            QRectF(gcx - 6.5, py, 20.0, hdr_h),
            int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
            "Game",
        )
        _draw_pixmap(painter, assets["playinfo"], QRectF(gcx + 12.0, py + 4.3, 6.5, 6.5))
    if pw > 140.0:
        _pill(
            painter,
            QRectF(player_rect.right() - 52.0, py + 3.5, 28.0, 8.0),
            "Healthy",
            fill=QColor(76, 175, 80, 56),
            border=QColor("#4caf50"),
            fg=QColor("#69d16d"),
            font=f_tiny,
            radius=2.5,
            border_w=0.6,
        )
    painter.setPen(QPen(QColor("#3d3d48"), 0.6))
    painter.drawLine(
        int(player_rect.right() - 21.0),
        int(py + 4.0),
        int(player_rect.right() - 21.0),
        int(py + 11.0),
    )
    _pill(
        painter,
        QRectF(player_rect.right() - 18.5, py + 3.5, 7.5, 8.0),
        fill=QColor(74, 159, 216, 46),
        border=QColor("#4a9fd8"),
        radius=2.0,
        border_w=0.6,
    )
    _pill(
        painter,
        QRectF(player_rect.right() - 9.5, py + 3.5, 7.5, 8.0),
        fill=QColor(224, 85, 85, 46),
        border=QColor("#e05555"),
        radius=2.0,
        border_w=0.6,
    )
    painter.restore()
    painter.setPen(QPen(QColor(palette.border_card), 0.9))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(p_path)

    # 4. Lower Block — Render Dashboard.
    dash_rect = QRectF(px, player_rect.bottom() + 5.0, pw, dash_h)
    _pill(
        painter,
        dash_rect,
        fill=QColor(palette.bg_elevated),
        border=QColor(palette.border_panel),
        radius=6.0,
        border_w=0.8,
    )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#7e68b8"))
    painter.drawRoundedRect(QRectF(px + 6.0, dash_rect.top() + 5.0, 8.0, 8.0), 2.0, 2.0)
    painter.setBrush(QColor("#c8c4d4"))
    painter.drawRoundedRect(
        QRectF(px + 17.0, dash_rect.top() + 7.0, min(88.0, pw * 0.42), 3.0),
        1.2,
        1.2,
    )
    painter.setFont(f_tiny)
    painter.setPen(QColor("#5bc967"))
    painter.drawText(
        QRectF(dash_rect.right() - 32.0, dash_rect.top() + 3.0, 20.0, 10.0),
        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
        "Ready",
    )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor("#4caf50"))
    painter.drawEllipse(QPointF(dash_rect.right() - 8.5, dash_rect.top() + 8.5), 2.6, 2.6)

    # Progress bar line + 0%.
    prog_y = dash_rect.top() + 17.0
    painter.setBrush(QColor(palette.border_card))
    painter.drawRoundedRect(QRectF(px + 6.0, prog_y, max(20.0, pw - 26.0), 2.2), 1.1, 1.1)
    painter.setFont(f_tiny)
    painter.setPen(QColor("#a8a8b2"))
    painter.drawText(
        QRectF(dash_rect.right() - 18.0, prog_y - 3.0, 12.0, 8.0),
        int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter),
        "0%",
    )

    # 6 action pills along bottom.
    b_gap = 3.0
    b_count = 6 if pw > 155.0 else 5
    b_w = (pw - 12.0 - b_gap * (b_count - 1)) / b_count
    b_y = dash_rect.bottom() - 13.5
    styles = (
        (QColor("#2c6e3b"), QColor("#49a85c")),
        (QColor("#282034"), accent),
        (QColor(accent.red(), accent.green(), accent.blue(), 110), accent),
        (QColor(palette.button_disabled_bg), QColor(palette.button_disabled_border)),
        (QColor(palette.button_disabled_bg), QColor(palette.button_disabled_border)),
        (QColor(palette.button_secondary_bg), QColor(palette.button_secondary_border)),
    )
    for idx in range(b_count):
        fill, border = styles[idx]
        _pill(
            painter,
            QRectF(px + 6.0 + idx * (b_w + b_gap), b_y, b_w, 9.0),
            fill=fill,
            border=border,
            radius=4.5,
            border_w=0.7,
        )

    painter.restore()
    painter.setPen(QPen(QColor(palette.border_default), 1.0))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawPath(outer_path)
    return lib_rect, player_col, docked_q, splitter_x


def _paint_render_queue_panel(
    painter: QPainter,
    rect: QRectF,
    palette,
    *,
    accent: QColor,
    floating: bool = True,
) -> None:
    """Draws the Render Queue panel matching Screenshot 6."""
    if floating:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 120))
        painter.drawRoundedRect(rect.adjusted(-2.0, 2.0, 2.0, 2.0), 8.0, 8.0)

    border = accent if floating else QColor(palette.border_panel)
    _pill(
        painter,
        rect,
        fill=QColor(palette.bg_elevated),
        border=border,
        radius=7.0,
        border_w=1.1 if floating else 0.8,
    )
    f_tiny = QFont(tok.FONT_FAMILIES[0])
    f_tiny.setPixelSize(5)
    f_tiny.setWeight(QFont.Weight.Bold)

    x, y, w = rect.left() + 5.0, rect.top() + 5.0, rect.width() - 10.0
    # Top tabs: [Render Queue] [Smart Deletor] [+] [pin].
    _pill(
        painter,
        QRectF(x, y, w * 0.36, 11.0),
        "RQ",
        fill=QColor(palette.bg_library_tab),
        border=accent,
        fg=QColor("#ffffff"),
        font=f_tiny,
        radius=4.5,
        border_w=0.8,
    )
    _pill(
        painter,
        QRectF(x + w * 0.36 + 3.0, y, w * 0.33, 11.0),
        "SD",
        fill=QColor(palette.bg_library_tab),
        border=QColor(palette.border_library_tab_idle),
        fg=QColor("#a8a8b2"),
        font=f_tiny,
        radius=4.5,
        border_w=0.7,
    )
    btn_sq = 11.0
    _pill(
        painter,
        QRectF(rect.right() - 5.0 - btn_sq * 2 - 2.5, y, btn_sq, btn_sq),
        "+",
        fill=QColor(palette.bg_library_tab),
        border=QColor(palette.border_library_tab_idle),
        fg=QColor("#e0e0ea"),
        font=f_tiny,
        radius=4.0,
        border_w=0.7,
    )
    _pill(
        painter,
        QRectF(rect.right() - 5.0 - btn_sq, y, btn_sq, btn_sq),
        fill=QColor(palette.bg_library_tab),
        border=QColor(palette.border_library_tab_idle),
        radius=4.0,
        border_w=0.7,
    )

    # Sub-toolbar pill: View [≡] | [clock] [Clear].
    tb_y = y + 15.0
    _pill(
        painter,
        QRectF(x, tb_y, w, 12.0),
        fill=QColor(palette.bg_library_toolbar),
        border=QColor(palette.border_card),
        radius=4.5,
        border_w=0.7,
    )
    painter.setFont(f_tiny)
    painter.setPen(QColor("#a8a8b2"))
    painter.drawText(
        QRectF(x + 4.0, tb_y, 20.0, 12.0),
        int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
        "View",
    )
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(accent)
    for idx in range(3):
        painter.drawRect(QRectF(x + 20.0, tb_y + 3.5 + idx * 2.1, 6.0, 1.1))
    _pill(
        painter,
        QRectF(rect.right() - 34.0, tb_y + 2.0, 9.0, 8.0),
        fill=QColor(palette.button_secondary_bg),
        border=QColor(palette.button_secondary_border),
        radius=2.2,
        border_w=0.6,
    )
    _pill(
        painter,
        QRectF(rect.right() - 23.0, tb_y + 2.0, 18.0, 8.0),
        "Clear",
        fill=QColor(palette.button_secondary_bg),
        border=QColor(palette.button_secondary_border),
        fg=QColor("#e0e0ea"),
        font=f_tiny,
        radius=2.2,
        border_w=0.6,
    )

    # Inner queue list container.
    list_y = tb_y + 16.0
    list_rect = QRectF(x, list_y, w, rect.bottom() - 5.0 - list_y)
    _pill(
        painter,
        list_rect,
        fill=QColor(palette.bg_clip_card_plate),
        border=QColor(palette.border_card),
        radius=5.0,
        border_w=0.7,
    )

    # Queue cards (card 1 amber border, card 2 accent border).
    card_h = 34.0
    for idx, edge in enumerate((QColor("#d4af37"), accent)):
        cy = list_y + 5.0 + idx * (card_h + 5.0)
        if cy + card_h > list_rect.bottom() - 4.0:
            break
        card = QRectF(x + 4.0, cy, w - 8.0, card_h)
        _pill(
            painter,
            card,
            fill=QColor("#242014" if idx == 0 else "#221a2d"),
            border=edge,
            radius=4.5,
            border_w=1.0,
        )
        # Thumbnail + yellow number badge.
        thumb = QRectF(card.left() + 3.5, card.top() + 5.0, 26.0, card_h - 10.0)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#5b5073" if idx == 0 else "#425075"))
        painter.drawRoundedRect(thumb, 2.5, 2.5)
        painter.setBrush(QColor("#f1c40f"))
        painter.drawEllipse(QPointF(thumb.left() + 5.0, thumb.top() + 5.0), 4.2, 4.2)
        painter.setFont(f_tiny)
        painter.setPen(QColor("#111015"))
        painter.drawText(
            QRectF(thumb.left() + 0.8, thumb.top() + 0.8, 8.4, 8.4),
            int(Qt.AlignmentFlag.AlignCenter),
            str(idx + 1),
        )
        # Title / date / codec / path lines.
        tx = thumb.right() + 4.0
        tw = card.right() - tx - 11.0
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#7e68b8"))
        painter.drawRoundedRect(QRectF(tx, card.top() + 5.5, 6.0, 6.0), 1.5, 1.5)
        painter.setBrush(QColor("#ececf2"))
        painter.drawRoundedRect(
            QRectF(tx + 8.0, card.top() + 6.5, max(8.0, tw - 8.0), 3.0), 1.0, 1.0
        )
        painter.setBrush(QColor("#8e8e9a"))
        painter.drawRoundedRect(QRectF(tx, card.top() + 14.0, max(8.0, tw * 0.72), 2.2), 0.8, 0.8)
        painter.setBrush(accent)
        painter.drawRoundedRect(QRectF(tx, card.top() + 19.5, max(8.0, tw * 0.86), 2.2), 0.8, 0.8)
        painter.setBrush(QColor("#e5c07b"))
        painter.drawRoundedRect(QRectF(tx, card.top() + 25.0, 4.5, 3.5), 0.8, 0.8)
        painter.setBrush(QColor("#7e7e8c"))
        painter.drawRoundedRect(
            QRectF(tx + 6.5, card.top() + 25.8, max(6.0, tw - 6.5), 2.0), 0.8, 0.8
        )
        # Red-tinted close dot.
        _pill(
            painter,
            QRectF(card.right() - 10.0, card.top() + 4.0, 6.5, 6.5),
            "×",
            fill=QColor(180, 70, 70, 90),
            border=QColor("#cf5c5c"),
            fg=QColor("#ffd6d6"),
            font=f_tiny,
            radius=3.2,
            border_w=0.6,
        )


def _parse_hover_queue_style(style: str) -> tuple[bool, str]:
    """Splits ``on|library_left`` style tokens into ``(enabled, side_layout)``."""
    raw = str(style or "on|library_left").strip().lower()
    if "|" in raw:
        state, side = raw.split("|", 1)
    else:
        state, side = raw, "library_left"
    return state != "off", normalize_shell_side_layout(side)


def _ease_in_out(t: float) -> float:
    t = max(0.0, min(1.0, t))
    return t * t * (3.0 - 2.0 * t)


def hover_queue_copy(style: str) -> tuple[str, str, str]:
    """Returns title, short line, and ? explanation for Hover Render Queue."""
    enabled, _side = _parse_hover_queue_style(style)
    if enabled:
        return (
            "On",
            "Slide Render Queue out on edge hover.",
            "Move the pointer to the Render Queue edge to slide the panel out over the player.",
        )
    return (
        "Off",
        "Keep Render Queue docked with a splitter.",
        "Render Queue stays permanently docked beside the player with a draggable splitter.",
    )


class HoverQueueDiagram(QWidget):
    """Animated minimalist Steempeg window for Hover Render Queue (on) or splitter (off)."""

    _W = 364
    _H = 214
    _TICK_MS = 33
    _LOOP_S = 3.0

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._enabled = True
        self._side = "library_left"
        self._phase = 0.0
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple | None = None
        self._player_col = QRectF(120.0, 23.0, 239.0, 140.0)
        self._timer = QTimer(self)
        self._timer.setInterval(self._TICK_MS)
        self._timer.timeout.connect(self._advance)
        self.setFixedSize(self._W, self._H)
        self.setStyleSheet("background: transparent;")

    def set_style(self, style: str) -> None:
        """Configures ``on|side`` or ``off|side`` and syncs the animation timer."""
        self._enabled, self._side = _parse_hover_queue_style(style)
        if not self._enabled:
            self._timer.stop()
            self._phase = 0.0
        elif self.isVisible() and not self._timer.isActive():
            self._timer.start()
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802 — Qt override
        super().showEvent(event)
        if self._enabled and not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:  # noqa: N802 — Qt override
        self._timer.stop()
        super().hideEvent(event)

    def _advance(self) -> None:
        self._phase = (self._phase + (self._TICK_MS / 1000.0) / self._LOOP_S) % 1.0
        self.update()

    def _anim_values(self) -> tuple[float, float]:
        p = self._phase
        if p < 0.20:
            return 0.0, 0.0
        if p < 0.40:
            return _ease_in_out((p - 0.20) / 0.20), 0.0
        if p < 0.58:
            return 1.0, _ease_in_out((p - 0.40) / 0.18)
        if p < 0.80:
            return 1.0, 1.0
        tail = _ease_in_out((p - 0.80) / 0.20)
        return 1.0 - tail, 1.0 - tail

    def _draw_cursor(self, painter: QPainter, tip: QPointF) -> None:
        pts = QPolygonF(
            [
                tip,
                QPointF(tip.x(), tip.y() + 12.0),
                QPointF(tip.x() + 3.0, tip.y() + 9.4),
                QPointF(tip.x() + 5.4, tip.y() + 13.5),
                QPointF(tip.x() + 7.2, tip.y() + 12.5),
                QPointF(tip.x() + 4.8, tip.y() + 8.4),
                QPointF(tip.x() + 8.6, tip.y() + 8.4),
            ]
        )
        painter.setPen(QPen(QColor("#111015"), 1.0))
        painter.setBrush(QColor("#ffffff"))
        painter.drawPolygon(pts)

    def _ensure_bg_pixmap(self, palette, accent: QColor, queue_left: bool, docked_w: float):
        """Caches the static Steempeg desktop layout behind the moving cursor/queue."""
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        key = (palette.name, accent.name(), queue_left, docked_w, round(dpr, 2))
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache
        pix = QPixmap(round(self._W * dpr), round(self._H * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        bp = QPainter(pix)
        bp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        _lib, player_col, docked_q, splitter_x = _paint_steempeg_app_layout(
            bp,
            float(self._W),
            float(self._H),
            palette,
            accent=accent,
            queue_left=queue_left,
            docked_queue_w=docked_w,
        )
        if not self._enabled and docked_q is not None and splitter_x is not None:
            outer_path = QPainterPath()
            outer_path.addRoundedRect(QRectF(0.5, 0.5, self._W - 1.0, self._H - 1.0), 8.0, 8.0)
            bp.setClipPath(outer_path)
            _paint_render_queue_panel(bp, docked_q, palette, accent=accent, floating=False)
            handle = QRectF(splitter_x, docked_q.top() + 6.0, 5.0, docked_q.height() - 12.0)
            bp.setPen(Qt.PenStyle.NoPen)
            bp.setBrush(QColor("#4a4a58"))
            bp.drawRoundedRect(handle, 2.0, 2.0)
            bp.setBrush(accent)
            bp.drawRoundedRect(
                QRectF(handle.left() + 1.2, handle.center().y() - 18.0, 2.6, 36.0),
                1.3,
                1.3,
            )
        bp.end()
        self._bg_cache = pix
        self._bg_cache_key = key
        self._player_col = player_col
        return pix

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        palette = ut.active_palette()
        accent = accent_qcolor(QColor("#b29ae7"))
        queue_left = self._side == SHELL_SIDE_QUEUE_LEFT
        docked_w = 0.0 if self._enabled else 102.0

        bg = self._ensure_bg_pixmap(palette, accent, queue_left, docked_w)
        _draw_pixmap(painter, bg, QRectF(0.0, 0.0, float(self._W), float(self._H)))

        if self._enabled:
            outer_path = QPainterPath()
            outer_path.addRoundedRect(QRectF(0.5, 0.5, self._W - 1.0, self._H - 1.0), 8.0, 8.0)
            painter.save()
            painter.setClipPath(outer_path)
            cursor_t, slide_t = self._anim_values()
            body_top = 23.0
            body_h = self._H - body_top - 5.0
            edge_x = 1.5 if queue_left else self._W - 4.5
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(accent)
            painter.drawRoundedRect(QRectF(edge_x, body_top + 16.0, 3.0, body_h - 32.0), 1.5, 1.5)

            if slide_t > 0.01:
                ov_w = 114.0
                if queue_left:
                    ov_x = -ov_w + (ov_w + 5.0) * slide_t
                else:
                    ov_x = self._W - (ov_w + 5.0) * slide_t
                ov_rect = QRectF(ov_x, body_top + 2.0, ov_w, body_h - 4.0)
                _paint_render_queue_panel(painter, ov_rect, palette, accent=accent, floating=True)

            player_col = self._player_col
            start = QPointF(player_col.center().x(), player_col.top() + 62.0)
            end = QPointF(10.0 if queue_left else self._W - 14.0, body_top + body_h * 0.44)
            tip = QPointF(
                start.x() + (end.x() - start.x()) * cursor_t,
                start.y() + (end.y() - start.y()) * cursor_t,
            )
            self._draw_cursor(painter, tip)
            painter.restore()

        painter.end()


def shell_tools_copy(style: str) -> tuple[str, str, str]:
    """Returns title, short line, and ? explanation for title-bar shell tools."""
    enabled = str(style or "").strip().lower() == "on"
    if enabled:
        return (
            "Title bar",
            "About, Updates, Settings, and Dev sit in the top bar.",
            "About, Updates, and Settings sit beside the version; Dev sits on the right.",
        )
    return (
        "Library footer",
        "About, Updates, Settings, and Dev sit under the library.",
        "All four buttons stay in the row below Choose Folder and Refresh.",
    )


class ShellToolsDiagram(QWidget):
    """Minimalist preview showing shell tools in the footer (off) or title bar only (on)."""

    _W_ON = 348
    _H_ON = 34
    _W_OFF = 348
    _H_OFF = 76

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._enabled = False
        self.setFixedSize(self._W_OFF, self._H_OFF)
        self.setStyleSheet("background: transparent;")

    def set_style(self, style: str) -> None:
        """Switches between footer (``off``) and title bar only (``on``) diagrams."""
        self._enabled = str(style or "").strip().lower() == "on"
        if self._enabled:
            self.setFixedSize(self._W_ON, self._H_ON)
        else:
            self.setFixedSize(self._W_OFF, self._H_OFF)
        self.update()

    def _icon_text_pill(
        self,
        painter: QPainter,
        rect: QRectF,
        icon_pix,
        text: str,
        *,
        fill: QColor,
        border: QColor,
        fg: QColor,
        font: QFont,
        icon_px: float = 11.0,
    ) -> None:
        _pill(painter, rect, fill=fill, border=border, radius=5.0, border_w=1.0)
        painter.setFont(font)
        text_w = painter.fontMetrics().horizontalAdvance(text)
        gap = 4.0
        total_w = icon_px + gap + text_w
        ix = rect.center().x() - total_w / 2.0
        _draw_pixmap(
            painter,
            icon_pix,
            QRectF(ix, rect.center().y() - icon_px / 2.0, icon_px, icon_px),
        )
        painter.setPen(fg)
        painter.drawText(
            QRectF(ix + icon_px + gap, rect.top(), text_w + 2.0, rect.height()),
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            text,
        )

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        del event
        assets = _ensure_assets()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        accent = accent_qcolor(QColor("#b29ae7"))
        hl_fill = QColor(accent.red(), accent.green(), accent.blue(), 48)

        frame = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        frame_path = QPainterPath()
        frame_path.addRoundedRect(frame, 8.0, 8.0)

        small_font = QFont(tok.FONT_FAMILIES[0])
        small_font.setPixelSize(9)
        small_font.setWeight(QFont.Weight.Bold)

        if self._enabled:
            painter.fillPath(frame_path, QColor("#1a1a22"))
            cy = self.height() / 2.0
            _draw_pixmap(painter, assets["logo"], QRectF(10.0, cy - 7.0, 14.0, 14.0))
            painter.setFont(small_font)
            name_w = painter.fontMetrics().horizontalAdvance("Steempeg")
            painter.setPen(QColor("#ffffff"))
            painter.drawText(
                QRectF(28.0, 0.0, name_w + 2.0, self.height()),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                "Steempeg",
            )
            badge_font = QFont(tok.FONT_FAMILIES[0])
            badge_font.setPixelSize(7)
            badge_font.setWeight(QFont.Weight.Bold)
            pro_x = 28.0 + name_w + 5.0
            _pill(
                painter,
                QRectF(pro_x, cy - 6.5, 22.0, 13.0),
                "PRO",
                fill=QColor("#b82c42"),
                border=QColor("#e0485e"),
                fg=QColor("#ffffff"),
                font=badge_font,
                radius=3.0,
            )
            painter.setFont(badge_font)
            ver_x = pro_x + 26.0
            ver_w = painter.fontMetrics().horizontalAdvance("v64")
            painter.setPen(QColor("#8c8c9c"))
            painter.drawText(
                QRectF(ver_x, 0.0, ver_w + 2.0, self.height()),
                int(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft),
                "v64",
            )
            # Highlighted About | Settings Updates.
            bx = ver_x + ver_w + 6.0
            _pill(
                painter, QRectF(bx, cy - 9.0, 18.0, 18.0),
                fill=hl_fill, border=accent, radius=5.0,
            )
            _draw_pixmap(painter, assets["info_white"], QRectF(bx + 3.5, cy - 5.5, 11.0, 11.0))
            sep_x = bx + 22.0
            painter.setPen(QPen(QColor("#444450"), 1.0))
            painter.drawLine(int(sep_x), int(cy - 6.5), int(sep_x), int(cy + 6.5))
            sx = sep_x + 4.0
            _pill(
                painter, QRectF(sx, cy - 9.0, 18.0, 18.0),
                fill=hl_fill, border=accent, radius=5.0,
            )
            _draw_pixmap(painter, assets["settings_white"], QRectF(sx + 3.5, cy - 5.5, 11.0, 11.0))
            ux = sx + 22.0
            _pill(
                painter, QRectF(ux, cy - 9.0, 18.0, 18.0),
                fill=hl_fill, border=accent, radius=5.0,
            )
            _draw_pixmap(painter, assets["update_white"], QRectF(ux + 3.5, cy - 5.5, 11.0, 11.0))

            # Right side: muted real utility icons + highlighted Dev + 125% + traffic lights.
            rx = self.width() - 12.0
            painter.setPen(Qt.PenStyle.NoPen)
            for color in ("#e05555", "#58c472", "#e5c07b"):
                painter.setBrush(QColor(color))
                painter.drawEllipse(QPointF(rx, cy), 3.0, 3.0)
                rx -= 11.0
            painter.setPen(QPen(QColor("#444450"), 1.0))
            painter.drawLine(int(rx + 3.0), int(cy - 6.5), int(rx + 3.0), int(cy + 6.5))
            rx -= 30.0
            _pill(
                painter,
                QRectF(rx, cy - 7.5, 29.0, 15.0),
                "125%",
                fill=QColor("#23232e"),
                border=QColor("#3a3a48"),
                fg=QColor("#d0d0dc"),
                font=badge_font,
                radius=3.5,
            )
            rx -= 22.0
            _pill(
                painter, QRectF(rx, cy - 9.0, 18.0, 18.0),
                fill=hl_fill, border=accent, radius=5.0,
            )
            _draw_pixmap(painter, assets["dev_white"], QRectF(rx + 3.5, cy - 5.5, 11.0, 11.0))
            for key in ("kofi", "help", "bell", "whats_new"):
                rx -= 14.5
                _draw_pixmap(painter, assets[key], QRectF(rx, cy - 5.0, 10.0, 10.0))
        else:
            painter.fillPath(frame_path, QColor("#181820"))
            # Top row: Choose Folder... + | Refresh ▾
            _pill(
                painter,
                QRectF(10.0, 10.0, 152.0, 24.0),
                "Choose Folder...",
                fill=QColor("#23232c"),
                border=QColor("#3a3a46"),
                fg=QColor("#dcdce6"),
                font=small_font,
                radius=5.0,
            )
            _pill(
                painter,
                QRectF(162.0, 10.0, 22.0, 24.0),
                "+",
                fill=QColor("#23232c"),
                border=QColor("#3a3a46"),
                fg=QColor("#dcdce6"),
                font=small_font,
                radius=5.0,
            )
            self._icon_text_pill(
                painter,
                QRectF(192.0, 10.0, 124.0, 24.0),
                assets["update_color"],
                "Refresh",
                fill=QColor("#23232c"),
                border=QColor("#3a3a46"),
                fg=QColor("#dcdce6"),
                font=small_font,
            )
            _pill(
                painter,
                QRectF(316.0, 10.0, 22.0, 24.0),
                "▾",
                fill=QColor("#23232c"),
                border=QColor("#3a3a46"),
                fg=QColor("#dcdce6"),
                font=small_font,
                radius=5.0,
            )

            # Bottom row: highlighted About / Updates / Settings / Dev with real assets.
            gap = 6.0
            avail = self.width() - 20.0 - gap * 3
            weights = (0.94, 1.12, 1.12, 0.82)
            total_wt = sum(weights)
            entries = (
                (assets["info_color"], "About"),
                (assets["update_color"], "Updates"),
                (assets["settings_color"], "Settings"),
                (assets["dev_white"], "Dev"),
            )
            px = 10.0
            for (pix, label), wt in zip(entries, weights):
                pw = avail * (wt / total_wt)
                self._icon_text_pill(
                    painter,
                    QRectF(px, 42.0, pw, 24.0),
                    pix,
                    label,
                    fill=hl_fill,
                    border=accent,
                    fg=QColor("#ffffff"),
                    font=small_font,
                )
                px += pw + gap

        painter.setPen(QPen(QColor("#3a3a44"), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPath(frame_path)
        painter.end()


def theme_preview_copy(theme: str) -> tuple[str, str, str]:
    """Returns display name, short line, and ? explanation for a UI theme."""
    key = ut.normalize_ui_theme(theme)
    if key == ut.UI_THEME_DEFAULT:
        return (
            "Default",
            "Classic neutral dark-gray surfaces.",
            "Default keeps the classic charcoal chrome and mid-gray panels.",
        )
    if key == ut.UI_THEME_TRUE_DARK_OLED:
        return (
            "TrueDark OLED",
            "Pure black background with crisp hairline borders.",
            "TrueDark OLED uses pure black surfaces separated by subtle hairlines.",
        )
    return (
        "TrueDark",
        "Stock unified dark surfaces with subtle depth.",
        "TrueDark is the stock look with deeper dark backgrounds and elevated cards.",
    )


def theme_preview_help(theme: str) -> str:
    """Explanation the ? circle shows for the active theme choice."""
    return theme_preview_copy(theme)[2]


class ThemePreviewDiagram(QWidget):
    """Authentic minimalist Steempeg window rendered with a theme's real palette colors."""

    _W = 364
    _H = 214

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._theme = ut.DEFAULT_UI_THEME
        self._bg_cache: QPixmap | None = None
        self._bg_cache_key: tuple | None = None
        self.setFixedSize(self._W, self._H)
        self.setStyleSheet("background: transparent;")

    def set_style(self, theme: str) -> None:
        """Switches the preview wireframe to ``theme``'s palette."""
        self._theme = ut.normalize_ui_theme(theme)
        self.update()

    def _ensure_pixmap(self, accent: QColor) -> QPixmap:
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        key = (self._theme, accent.name(), round(dpr, 2))
        if self._bg_cache is not None and self._bg_cache_key == key:
            return self._bg_cache
        pix = QPixmap(round(self._W * dpr), round(self._H * dpr))
        pix.setDevicePixelRatio(dpr)
        pix.fill(Qt.GlobalColor.transparent)
        bp = QPainter(pix)
        bp.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        bp.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        _paint_steempeg_app_layout(
            bp,
            float(self._W),
            float(self._H),
            ut.palette_for(self._theme),
            accent=accent,
            queue_left=False,
            docked_queue_w=0.0,
        )
        bp.end()
        self._bg_cache = pix
        self._bg_cache_key = key
        return pix

    def paintEvent(self, event) -> None:  # noqa: N802 — Qt override
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        accent = accent_qcolor(QColor("#b29ae7"))
        pix = self._ensure_pixmap(accent)
        _draw_pixmap(painter, pix, QRectF(0.0, 0.0, float(self._W), float(self._H)))
        painter.end()


class ThemePreviewCombo(ClipCardStyleCombo):
    """Theme selector with wireframe preview and optional Settings-window hover preview."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        on_hover_theme=None,
        on_popup_closed=None,
    ):
        super().__init__(
            parent,
            diagram_factory=ThemePreviewDiagram,
            copy_of=theme_preview_copy,
        )
        self._on_hover_theme = on_hover_theme
        self._on_popup_closed = on_popup_closed
        self._popup_active = False
        self._pending_theme = ""
        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(60)
        self._hover_timer.timeout.connect(self._emit_hover_theme)

    def showPopup(self) -> None:  # noqa: N802 — Qt override
        self._popup_active = True
        super().showPopup()

    def _schedule_hover_theme(self, theme: str) -> None:
        if not self._popup_active or not callable(self._on_hover_theme) or not theme:
            return
        normalized = ut.normalize_ui_theme(theme)
        if normalized == self._pending_theme and self._hover_timer.isActive():
            return
        self._pending_theme = normalized
        self._hover_timer.start()

    def _emit_hover_theme(self) -> None:
        if self._popup_active and callable(self._on_hover_theme) and self._pending_theme:
            self._on_hover_theme(self._pending_theme)

    def _show_chosen(self) -> None:
        super()._show_chosen()
        self._schedule_hover_theme(str(self.currentData() or ""))

    def _show_under_cursor(self) -> None:
        super()._show_under_cursor()
        view = self.view()
        if view is None or not self._popup_is_open():
            return
        from PySide6.QtGui import QCursor

        chosen = str(self.currentData() or "")
        theme = chosen
        viewport = view.viewport()
        if viewport is not None:
            pos = viewport.mapFromGlobal(QCursor.pos())
            if viewport.rect().contains(pos):
                index = view.indexAt(pos)
                if index.isValid():
                    theme = str(self.itemData(index.row()) or chosen)
        self._schedule_hover_theme(theme)

    def _on_highlighted(self, index: int) -> None:
        super()._on_highlighted(index)
        if self._popup_is_open() and index >= 0:
            self._schedule_hover_theme(str(self.itemData(index) or ""))

    def hidePopup(self) -> None:  # noqa: N802 — Qt override
        was_open = self._popup_active
        self._popup_active = False
        self._hover_timer.stop()
        self._pending_theme = ""
        super().hidePopup()
        if was_open and callable(self._on_popup_closed):
            self._on_popup_closed(str(self.currentData() or ""))
