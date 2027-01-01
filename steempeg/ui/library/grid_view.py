"""A clip card for the library grid: thumbnail, title, date and a type badge."""
from __future__ import annotations

import os
from typing import Callable, Optional, Sequence

import PySide6.QtCore as qtc
import PySide6.QtGui as qtg
import PySide6.QtWidgets as qtw

from steempeg.infra.paths import get_resource_path
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as _ut
from steempeg.ui.library.card_sizes import card_size_spec
from steempeg.ui.widgets.overflow_marquee import OverflowMarqueeLabel
from steempeg.ui.widgets.tag_strip_marquee import TagDotsWidget, TagStripMarquee


def _clip_plate_color() -> str:
    return _ut.clip_card_chrome()[1]


def _clip_footer_color() -> str:
    return _ut.clip_card_chrome()[0]


def _overlay_inset(spec) -> int:
    """Keep CLIP / queue badges off the thumb bottom seam (Medium felt glued)."""
    if getattr(spec, "footer_mode", "") == "info":
        return 5
    if getattr(spec, "footer_mode", "") == "compact":
        return 8
    return 6


def _title_label_style(font_px: int) -> str:
    return (
        f"QLabel {{ color: #e0e0e0; font-weight: bold; font-size: {font_px}px; "
        f"font-family: {tok.FONT_APP}; background: transparent; border: none; }}"
    )


def _meta_label_style(font_px: int) -> str:
    return (
        f"QLabel {{ color: #888888; font-size: {font_px}px; "
        f"font-family: {tok.FONT_APP}; background: transparent; border: none; }}"
    )


from steempeg.ui.design_tokens import CARD_PRESS_DURATION_MS, CARD_PRESS_SCALE
from steempeg.ui.widgets.press_feedback import repaint_widget_margin
from steempeg.ui.widgets.thumb_loading_overlay import ThumbLoadingOverlay

_QUEUE_BADGE_CYCLE_MS = 1000
# Small ClipCard: hover thumb this long → fade game icon / CLIP / queue / health.
_THUMB_PEEK_DELAY_MS = 2000
_THUMB_PEEK_FADE_MS = 220
_THUMB_REVEAL_MS = 220
_CARD_REVEAL_MS = 220


class _ThumbnailLabel(qtw.QLabel):
    """Fade the image independently of the badges painted above it."""

    def __init__(self, parent):
        super().__init__(parent)
        self._reveal: Optional[qtc.QVariantAnimation] = None
        self._plate: Optional[qtg.QPixmap] = None
        self._live_frame: Optional[qtg.QImage] = None
        self._live_radii: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._live_clip_key: Optional[tuple[int, int, tuple[float, float, float, float]]] = None
        self._live_clip_path: Optional[qtg.QPainterPath] = None

    def _ensure_live_clip_path(self) -> qtg.QPainterPath:
        w, h = self.width(), self.height()
        key = (w, h, self._live_radii)
        if self._live_clip_path is None or self._live_clip_key != key:
            tl, tr, br, bl = self._live_radii
            self._live_clip_path = _asymmetric_round_rect(
                float(w), float(h), tl, tr, br, bl, inset=1.0
            )
            self._live_clip_key = key
        return self._live_clip_path

    def set_live_frame(
        self,
        image: Optional[qtg.QImage],
        radii: tuple[int, int, int, int] = (0, 0, 0, 0),
    ) -> None:
        if image is None or image.isNull():
            had = self._live_frame is not None
            self._live_frame = None
            if had:
                self.update()
            return
        self._live_frame = image
        self._live_radii = tuple(float(r) for r in radii)
        self.update()

    def update_live_radii(self, radii: tuple[int, int, int, int]) -> None:
        self._live_radii = tuple(float(r) for r in radii)
        self._live_clip_key = None
        if self._live_frame is not None:
            self.update()

    def is_revealing(self) -> bool:
        return self._reveal is not None

    def reveal(self, plate: qtg.QPixmap, delay_ms: int = 0) -> None:
        if self._reveal is not None:
            return
        self._plate = plate
        animation = qtc.QVariantAnimation(self)
        animation.setDuration(_THUMB_REVEAL_MS)
        animation.setStartValue(0.0)
        animation.setEndValue(1.0)
        animation.setEasingCurve(qtc.QEasingCurve.Type.OutCubic)
        animation.valueChanged.connect(lambda _value: self.update())
        animation.finished.connect(self._finish_reveal)
        self._reveal = animation
        if delay_ms:
            qtc.QTimer.singleShot(
                delay_ms, animation,
                lambda: animation.start() if self._reveal is animation else None,
            )
        else:
            animation.start()
        self.update()

    def _finish_reveal(self) -> None:
        animation = self._reveal
        if animation is None:
            return
        animation.stop()
        animation.deleteLater()
        self._reveal = None
        self._plate = None
        self.update()

    def paintEvent(self, event) -> None:
        live = self._live_frame
        if live is not None and not live.isNull():
            w, h = float(self.width()), float(self.height())
            if w > 0.0 and h > 0.0:
                path = self._ensure_live_clip_path()
                painter = qtg.QPainter(self)
                painter.setRenderHint(qtg.QPainter.RenderHint.Antialiasing, True)
                painter.setRenderHint(qtg.QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.setClipPath(path)
                painter.fillPath(path, qtg.QColor(_clip_plate_color()))
                painter.drawImage(
                    qtc.QRectF(0.0, 0.0, w, h),
                    live,
                    qtc.QRectF(live.rect()),
                )
            return
        animation = self._reveal
        if animation is None:
            super().paintEvent(event)
            return
        target = qtc.QRectF(0.0, 0.0, float(self.width()), float(self.height()))
        painter = qtg.QPainter(self)
        painter.setRenderHint(qtg.QPainter.RenderHint.SmoothPixmapTransform, True)
        if self._plate is not None and not self._plate.isNull():
            painter.drawPixmap(target, self._plate, qtc.QRectF(self._plate.rect()))
        pix = self.pixmap()
        if not pix.isNull():
            painter.setOpacity(animation.currentValue() or 0.0)
            painter.drawPixmap(target, pix, qtc.QRectF(pix.rect()))


class _CardRevealVeil(qtw.QWidget):
    """Lightweight painted dissolve veil so new ClipCards avoid QGraphicsOpacityEffect."""

    def __init__(self, parent, *, on_finished=None) -> None:
        super().__init__(parent)
        self._opacity: float = 1.0
        self._anim: Optional[qtc.QVariantAnimation] = None
        self._on_finished = on_finished
        self.setAttribute(qtc.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(qtc.Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def is_revealing(self) -> bool:
        return self._anim is not None

    def start(self, delay_ms: int = 0) -> None:
        if self._anim is not None:
            return
        self._opacity = 1.0
        anim = qtc.QVariantAnimation(self)
        anim.setDuration(_CARD_REVEAL_MS)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(qtc.QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_value_changed)
        anim.finished.connect(self.finish)
        self._anim = anim
        if delay_ms > 0:
            qtc.QTimer.singleShot(
                int(delay_ms),
                anim,
                lambda: anim.start() if self._anim is anim else None,
            )
        else:
            anim.start()
        self.update()

    def _on_value_changed(self, value) -> None:
        self._opacity = float(value or 0.0)
        self.update()

    def finish(self) -> None:
        anim = self._anim
        if anim is not None:
            self._anim = None
            anim.stop()
            anim.deleteLater()
        self._opacity = 0.0
        self.hide()
        cb = self._on_finished
        self._on_finished = None
        if cb is not None:
            cb(self)

    def paintEvent(self, event) -> None:  # noqa: N802
        alpha = round(255.0 * self._opacity)
        if alpha <= 0:
            return
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0:
            return
        parent = self.parent()
        radii = parent._corner_radii() if hasattr(parent, "_corner_radii") else (0, 0, 0, 0)
        tl, tr, br, bl = radii
        color = qtg.QColor(_ut.active_palette().bg_elevated)
        color.setAlpha(max(0, min(255, alpha)))
        path = _asymmetric_round_rect(w, h, tl, tr, br, bl)
        painter = qtg.QPainter(self)
        painter.setRenderHint(qtg.QPainter.RenderHint.Antialiasing, True)
        painter.fillPath(path, color)


class _CardBorderOverlay(qtw.QWidget):
    """QPainter border ring — avoids Qt QSS fractional-DPI right-edge clipping."""

    def __init__(self, parent) -> None:
        super().__init__(parent)
        self._border_width: float = 2.0
        self._border_color: str = "#383838"
        self._radii: tuple[int, int, int, int] = (12, 12, 12, 12)
        self.setAttribute(qtc.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(qtc.Qt.WidgetAttribute.WA_TranslucentBackground, True)

    def set_border(
        self, width: float, color: str, radii: tuple[int, int, int, int]
    ) -> None:
        state = (float(width), str(color), tuple(int(r) for r in radii))
        if (self._border_width, self._border_color, self._radii) == state:
            return
        self._border_width, self._border_color, self._radii = state
        self.update()

    def paintEvent(self, event) -> None:  # noqa: N802
        w, h = self.width(), self.height()
        if w <= 0 or h <= 0 or self._border_width <= 0:
            return
        tl, tr, br, bl = self._radii
        inset = self._border_width / 2.0
        path = _asymmetric_round_rect(
            float(w), float(h), tl, tr, br, bl, inset=inset
        )
        painter = qtg.QPainter(self)
        painter.setRenderHint(qtg.QPainter.RenderHint.Antialiasing, True)
        pen = qtg.QPen(
            qtg.QColor(self._border_color),
            self._border_width,
            qtc.Qt.PenStyle.SolidLine,
            qtc.Qt.PenCapStyle.FlatCap,
            qtc.Qt.PenJoinStyle.MiterJoin,
        )
        painter.setPen(pen)
        painter.setBrush(qtc.Qt.BrushStyle.NoBrush)
        painter.drawPath(path)


def _asymmetric_round_rect(
    w: float,
    h: float,
    tl: float,
    tr: float,
    br: float,
    bl: float,
    *,
    inset: float = 0.0,
) -> qtg.QPainterPath:
    """Clockwise path with independent corner radii (CSS-style tl/tr/br/bl)."""
    path = qtg.QPainterPath()
    x0 = float(inset)
    y0 = float(inset)
    rw = float(w) - 2.0 * x0
    rh = float(h) - 2.0 * y0
    if rw <= 0.0 or rh <= 0.0:
        return path

    def _r(val: float) -> float:
        r = float(val)
        if r <= 0.0:
            return 0.0
        return max(0.0, min(r - x0, rw / 2.0, rh / 2.0))

    tl = _r(tl)
    tr = _r(tr)
    br = _r(br)
    bl = _r(bl)
    x1 = x0 + rw
    y1 = y0 + rh
    path.moveTo(x0 + tl, y0)
    path.lineTo(x1 - tr, y0)
    if tr > 0:
        path.arcTo(x1 - 2.0 * tr, y0, 2.0 * tr, 2.0 * tr, 90.0, -90.0)
    else:
        path.lineTo(x1, y0)
    path.lineTo(x1, y1 - br)
    if br > 0:
        path.arcTo(x1 - 2.0 * br, y1 - 2.0 * br, 2.0 * br, 2.0 * br, 0.0, -90.0)
    else:
        path.lineTo(x1, y1)
    path.lineTo(x0 + bl, y1)
    if bl > 0:
        path.arcTo(x0, y1 - 2.0 * bl, 2.0 * bl, 2.0 * bl, 270.0, -90.0)
    else:
        path.lineTo(x0, y1)
    path.lineTo(x0, y0 + tl)
    if tl > 0:
        path.arcTo(x0, y0, 2.0 * tl, 2.0 * tl, 180.0, -90.0)
    else:
        path.lineTo(x0, y0)
    path.closeSubpath()
    return path


def _cover_crop_pixmap(source: qtg.QPixmap, w: int, h: int) -> qtg.QPixmap:
    if source.isNull():
        return source
    if source.width() == w and source.height() == h:
        return source
    x = max(0, (source.width() - w) // 2)
    y = max(0, (source.height() - h) // 2)
    return source.copy(x, y, w, h)


def _clip_pixmap_to_corners(
    source: qtg.QPixmap,
    tl: float,
    tr: float,
    br: float,
    bl: float,
    *,
    w: int = 254,
    h: int = 144,
) -> qtg.QPixmap:
    """QLabel ignores stylesheet border-radius on pixmaps — bake the clip."""
    if source.isNull():
        return source
    dpr = source.devicePixelRatio()
    pixel_w, pixel_h = round(w * dpr), round(h * dpr)
    cropped = _cover_crop_pixmap(source, pixel_w, pixel_h)
    out = qtg.QPixmap(pixel_w, pixel_h)
    out.setDevicePixelRatio(dpr)
    out.fill(qtc.Qt.GlobalColor.transparent)
    path = _asymmetric_round_rect(float(w), float(h), tl, tr, br, bl, inset=1.0)
    painter = qtg.QPainter(out)
    painter.setRenderHint(qtg.QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(qtg.QPainter.RenderHint.SmoothPixmapTransform, True)
    painter.setClipPath(path)
    painter.fillPath(path, qtg.QColor(_clip_plate_color()))
    painter.drawPixmap(
        qtc.QRectF(0.0, 0.0, float(w), float(h)),
        cropped,
        qtc.QRectF(cropped.rect()),
    )
    painter.end()
    return out


def _format_compact_meta(date_str: str) -> str:
    """Single-line meta for Medium: ``date · time · duration`` (drop empties)."""
    raw = (date_str or "").strip()
    if not raw:
        return ""
    dur = ""
    main = raw
    if "•" in raw:
        main, _, rest = raw.partition("•")
        dur = rest.strip()
        if dur in ("--:--", "—", "--"):
            dur = ""
    lines = [ln.strip() for ln in main.replace("\r", "").split("\n") if ln.strip()]
    parts: list[str] = []
    if lines:
        parts.append(lines[0])
    if len(lines) > 1:
        parts.append(lines[1])
    if dur:
        parts.append(dur)
    return " · ".join(parts)


class ClipCard(qtw.QWidget):
    def __init__(
        self,
        title,
        date_str,
        badge_text,
        thumb_path,
        icon_path,
        row_idx,
        health_color: Optional[str] = None,
        status_badge: Optional[str] = None,
        round_icon: bool = False,
        queue_index: Optional[int] = None,
        queue_color: Optional[str] = None,
        on_left_click: Optional[Callable[[qtc.QMouseEvent], None]] = None,
        on_right_click: Optional[Callable[[qtc.QMouseEvent], None]] = None,
        on_hover_preview_enter: Optional[Callable[["ClipCard"], None]] = None,
        on_hover_preview_leave: Optional[Callable[["ClipCard"], None]] = None,
        card_size: Optional[str] = None,
        info_tip: Optional[str] = None,
        parent=None,
        *,
        thumb_image: qtg.QImage | None = None,
        tags: Sequence[tuple[str, str]] = (),
        note: str = "",
    ):
        super().__init__(parent)
        from steempeg.ui.library.card_sizes import (
            CARD_SIZE_BIG,
            normalize_card_size,
        )

        self.row_idx = row_idx
        self._on_left_click = on_left_click
        self._on_right_click = on_right_click
        self._on_hover_preview_enter = on_hover_preview_enter
        self._on_hover_preview_leave = on_hover_preview_leave
        self._hover_preview_active = False
        self._selected = False
        self._hovered = False
        self._pressed = False
        # Context menu target. Separate from selection: right-click does not select.
        self._context_lit = False
        self._context_blink = False
        self._locate_pulse = False
        self._locate_pulse_timer: Optional[qtc.QTimer] = None
        self._press_scale = 1.0
        self._press_anim: Optional[qtc.QVariantAnimation] = None
        # Grab+paint press path (ScreenshotPhoto-style). QGraphicsEffect on a
        # composite card never scaled the child labels/thumb visibly.
        self._press_snapshot: Optional[qtg.QPixmap] = None
        self._press_hidden_children: list[qtw.QWidget] = []
        self.setObjectName("ClipCard")

        self._card_size = normalize_card_size(card_size, default=CARD_SIZE_BIG)
        self._spec = card_size_spec(self._card_size)
        self._info_tip = (info_tip or "").strip()
        self._base_info_tip = self._info_tip
        self._raw_date_str = date_str or ""
        self._tags: tuple[tuple[str, str], ...] = ()
        self._note: str = ""
        self._tag_strip: Optional[TagStripMarquee] = None
        self._tag_dots: Optional[TagDotsWidget] = None
        self._left_footer_layout: Optional[qtw.QVBoxLayout] = None
        self._info_label: Optional[qtw.QLabel] = None
        cw, ch = self._spec.card_w, self._spec.card_h
        tw, th = self._spec.thumb_w, self._spec.thumb_h
        self._cw, self._ch, self._tw, self._th = cw, ch, tw, th

        self.setFixedSize(cw, ch)

        layout = qtw.QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.thumb_label = _ThumbnailLabel(self)
        self.thumb_label.setFixedSize(tw, th)
        self.thumb_label.setAttribute(qtc.Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # Transparent so baked corner alpha shows the panel behind, not a square fill.
        self.thumb_label.setStyleSheet("background-color: transparent; border: none;")
        # top | mid | bottom | both — Round style only: shelf flush vs panel edges
        self._edge_role = "mid"
        self._thumb_raw: Optional[qtg.QPixmap] = None
        self._thumbnail_revealed = False
        self._reveal_veil: Optional[_CardRevealVeil] = None
        self._card_revealed = False

        if thumb_image is not None or thumb_path:
            pixmap = (qtg.QPixmap.fromImage(thumb_image) if thumb_image is not None
                      else qtg.QPixmap(thumb_path))
            if not pixmap.isNull():
                self._thumb_raw = self._scaled_thumbnail(pixmap)

        icon_px = self._spec.icon_px
        self.icon_label = qtw.QLabel(self.thumb_label)
        self.icon_label.setFixedSize(icon_px, icon_px)
        self.icon_label.move(6 if self._spec.footer_mode == "info" else 8, 6 if self._spec.footer_mode == "info" else 8)
        self.icon_label.setStyleSheet("background: transparent; border: none;")
        pix_path = icon_path if icon_path and os.path.exists(icon_path) else get_resource_path("unknown_icon.png")
        from steempeg.ui.icon_shape import (
            ICON_SHAPE_CIRCLE,
            get_icon_shape,
            shaped_game_icon_pixmap,
        )

        # Unknown badge stays circular for recognition; games follow Settings → Visual.
        use_force_circle = round_icon or (
            pix_path and os.path.basename(pix_path).lower() == "unknown_icon.png"
        )
        shape = ICON_SHAPE_CIRCLE if use_force_circle else get_icon_shape()
        if pix_path and os.path.exists(pix_path):
            from steempeg.ui.icon_utils import apply_square_icon

            src = qtg.QPixmap(pix_path)
            shaped = shaped_game_icon_pixmap(src, icon_px, shape) if not src.isNull() else None
            apply_square_icon(self.icon_label, shaped, icon_px)

        inset = _overlay_inset(self._spec)
        self.badge_label = qtw.QLabel(badge_text, self.thumb_label)
        self.badge_label.setStyleSheet(
            f"background-color: #b29ae7; color: black; font-weight: bold; font-size: {self._spec.badge_font}px;"
            f"font-family: {tok.FONT_APP}; border-radius: 4px; padding: 2px 6px;"
        )
        self.badge_label.adjustSize()
        badge_w = self.badge_label.width()
        self.badge_label.move(
            tw - badge_w - inset,
            th - self.badge_label.height() - inset,
        )
        # Small keeps CLIP — only the old ⓘ-only strip hid it.

        footer_bg = _clip_footer_color()
        plate = _clip_plate_color()

        if status_badge and self._spec.footer_mode != "info":
            self.status_badge_label = qtw.QLabel(status_badge, self.thumb_label)
            self.status_badge_label.setStyleSheet(
                f"background-color: #555555; color: #e0e0e0; font-weight: bold; font-size: 10px;"
                f"font-family: {tok.FONT_APP}; border-radius: 4px; padding: 2px 6px;"
            )
            self.status_badge_label.adjustSize()
            self.status_badge_label.move(
                inset,
                th - self.status_badge_label.height() - inset,
            )

        if health_color:
            # True circle: radius = half the box (border counts toward the box).
            hd = self._spec.health_dot
            self.health_dot = qtw.QLabel(self.thumb_label)
            self.health_dot.setFixedSize(hd, hd)
            self.health_dot.setStyleSheet(
                f"background-color: {health_color};"
                f"border: 2px solid {plate};"
                f"border-radius: {hd // 2}px;"
            )
            self.health_dot.move(tw - hd - inset, inset)

        # Queue index (portable Choose a clip) — bottom-left; game icon stays top-left.
        qb = self._spec.queue_badge
        self.queue_index_badge = qtw.QLabel(self.thumb_label)
        self.queue_index_badge.setFixedSize(qb, qb)
        self.queue_index_badge.setAlignment(qtc.Qt.AlignmentFlag.AlignCenter)
        self.queue_index_badge.move(inset, th - qb - inset)
        self.queue_index_badge.hide()
        self._queue_badge_entries: list[tuple[int, str]] = []
        self._queue_badge_cycle_i = 0
        self._queue_badge_timer: Optional[qtc.QTimer] = None
        self.set_queue_badge(queue_index, queue_color)

        # Note indicator (bottom-left; shifts right beside queue badge when both show).
        nb = 17 if self._spec.footer_mode == "info" else (20 if self._spec.footer_mode == "compact" else 22)
        self.note_badge_label = qtw.QLabel(self.thumb_label)
        self.note_badge_label.setFixedSize(nb, nb)
        self.note_badge_label.setAlignment(qtc.Qt.AlignmentFlag.AlignCenter)
        self.note_badge_label.setStyleSheet("background: transparent; border: none;")
        self.note_badge_label.hide()
        self._note_badge_px = nb

        text_widget = qtw.QWidget()
        self._footer_widget = text_widget
        text_widget.setStyleSheet(f"""
            QWidget {{
                background-color: {footer_bg};
                border: none;
                border-top-left-radius: 12px;
                border-top-right-radius: 12px;
                border-bottom-left-radius: 0px;
                border-bottom-right-radius: 0px;
            }}
        """)

        pad = self._spec.footer_pad_h
        title_lbl = OverflowMarqueeLabel(title.strip())
        title_lbl.setStyleSheet(_title_label_style(self._spec.title_font))
        self.title_lbl = title_lbl

        date_lbl = qtw.QLabel(date_str)
        date_lbl.setTextInteractionFlags(qtc.Qt.TextInteractionFlag.NoTextInteraction)
        date_lbl.setStyleSheet(_meta_label_style(self._spec.meta_font))
        date_lbl.setSizePolicy(
            qtw.QSizePolicy.Policy.Maximum, qtw.QSizePolicy.Policy.Preferred
        )
        self.date_lbl = date_lbl

        if self._spec.footer_mode == "compact":
            # Title + meta — roomier pads; title face matches Big (13px + FONT_APP).
            text_layout = qtw.QVBoxLayout(text_widget)
            text_layout.setContentsMargins(pad, 6, pad, 6)
            text_layout.setSpacing(3)
            title_lbl.setSizePolicy(
                qtw.QSizePolicy.Policy.Expanding, qtw.QSizePolicy.Policy.Preferred
            )
            date_lbl.setSizePolicy(
                qtw.QSizePolicy.Policy.Expanding, qtw.QSizePolicy.Policy.Preferred
            )
            date_lbl.setToolTip(date_str)
            date_lbl.setText(_format_compact_meta(date_str))
            meta_row = qtw.QHBoxLayout()
            meta_row.setContentsMargins(0, 0, 0, 0)
            meta_row.setSpacing(4)
            tag_dots = TagDotsWidget(dot_px=7, gap_px=3, max_dots=4)
            tag_dots.hide()
            self._tag_dots = tag_dots
            meta_row.addWidget(date_lbl, 1)
            meta_row.addWidget(tag_dots, 0, qtc.Qt.AlignmentFlag.AlignVCenter)
            text_layout.addWidget(title_lbl)
            text_layout.addLayout(meta_row)
        else:
            text_layout = qtw.QHBoxLayout(text_widget)
            text_layout.setContentsMargins(pad, 0, pad, 0)
            text_layout.setSpacing(6 if self._spec.footer_mode == "info" else 8)

            if self._spec.footer_mode == "info":
                # [ game name marquee | tag dots? | info.png ] — one strip; tip holds date/duration.
                tip = self._info_tip or f"{title.strip()}\n{date_str}".strip()
                text_layout.setContentsMargins(pad, 4, max(4, pad - 2), 4)
                text_layout.setSpacing(4)
                title_lbl.setSizePolicy(
                    qtw.QSizePolicy.Policy.Expanding, qtw.QSizePolicy.Policy.Preferred
                )
                from steempeg.ui.icon_assets import title_bar_info_pixmap

                info_px = max(12, min(14, int(self._spec.icon_px) - 2))
                info_btn = qtw.QLabel()
                info_btn.setFixedSize(info_px, info_px)
                info_btn.setAlignment(qtc.Qt.AlignmentFlag.AlignCenter)
                info_btn.setStyleSheet(
                    "QLabel { background: transparent; border: none; }"
                )
                info_pix = title_bar_info_pixmap("#b29ae7", info_px)
                if not info_pix.isNull():
                    info_btn.setPixmap(info_pix)
                else:
                    info_btn.setText("i")
                    info_btn.setStyleSheet(
                        f"QLabel {{ color: #b29ae7; font-weight: bold; font-size: {info_px}px; "
                        f"font-family: {tok.FONT_APP}; background: transparent; border: none; }}"
                    )
                info_btn.setToolTip(tip)
                self._info_label = info_btn
                tag_dots = TagDotsWidget(dot_px=6, gap_px=2, max_dots=3)
                tag_dots.hide()
                self._tag_dots = tag_dots
                text_layout.addWidget(title_lbl, 1)
                text_layout.addWidget(tag_dots, 0, qtc.Qt.AlignmentFlag.AlignVCenter)
                text_layout.addWidget(info_btn, 0, qtc.Qt.AlignmentFlag.AlignVCenter)
                date_lbl.hide()
                self._base_info_tip = tip
                self._info_tip = tip
                self.setToolTip(tip)
            else:
                left_box = qtw.QWidget()
                left_box.setStyleSheet("background: transparent; border: none;")
                left_lay = qtw.QVBoxLayout(left_box)
                left_lay.setContentsMargins(0, 2, 0, 2)
                left_lay.setSpacing(1)
                left_lay.setAlignment(qtc.Qt.AlignmentFlag.AlignVCenter)
                self._left_footer_layout = left_lay
                tag_strip = TagStripMarquee(font_px=10, dot_px=6)
                tag_strip.hide()
                self._tag_strip = tag_strip
                left_lay.addWidget(title_lbl)
                left_lay.addWidget(tag_strip)
                text_layout.addWidget(left_box, 1)
                text_layout.addWidget(date_lbl, 0)

        layout.addWidget(self.thumb_label)
        layout.addWidget(text_widget)

        # The list itself can't draw a hover border: the card sits on top and eats the
        # mouse, so QListWidget::item:hover never fires, and a border on the card widget
        # is hidden behind the thumbnail/text children. This transparent overlay draws
        # the whole border (default / hover / selected) on top of everything instead.
        self._border_overlay = _CardBorderOverlay(self)
        self._border_overlay.setGeometry(0, 0, cw, ch)

        # Clicks must hit the card, not child labels — viewport filters never see child events.
        for child in self.findChildren(qtw.QWidget):
            if child is not self:
                child.setAttribute(qtc.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._border_overlay.raise_()
        self._apply_selection_style()
        # Dim overlay (not QGraphicsOpacityEffect) — opacity made the QListWidgetItem
        # sort-key text ("000084") bleed through empty thumbs.
        self._dim_veil = qtw.QFrame(self)
        self._dim_veil.setGeometry(0, 0, cw, ch)
        self._dim_veil.setStyleSheet("background-color: rgba(0, 0, 0, 140); border: none;")
        self._dim_veil.setAttribute(qtc.Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._dim_veil.hide()
        self._dim_dead = False
        self._dim_no_preview = not self.has_thumbnail()
        self._sync_unavailable_dim()

        # Opening spinner sits on the thumbnail banner only.
        self._loading = False
        self._load_overlay = ThumbLoadingOverlay(self.thumb_label, radius=16.0, pen_w=4)
        self._load_overlay.setGeometry(0, 0, tw, th)
        self._load_overlay.hide()

        self._border_overlay.raise_()
        self._apply_edge_radii()

        # Small only (v50): linger on thumb → fade plaques to inspect the preview.
        # v51: Settings toggle for Big/Medium too (not stock unless Emily flips it).
        self._thumb_peek_enabled = self._spec.footer_mode == "info"
        self._thumb_hovering = False
        self._thumb_overlays_peeked = False
        self._peek_targets: list[qtw.QWidget] = []
        self._peek_fade_group: Optional[qtc.QParallelAnimationGroup] = None
        self._peek_timer = qtc.QTimer(self)
        self._peek_timer.setSingleShot(True)
        self._peek_timer.setInterval(_THUMB_PEEK_DELAY_MS)
        self._peek_timer.timeout.connect(self._fade_thumb_plaques_out)
        if self._thumb_peek_enabled:
            self.setMouseTracking(True)
        if tags:
            self.set_tags(tags)
        if note:
            self.set_note(note)

    def _sync_metadata_tooltip(self) -> None:
        parts: list[str] = []
        if self._base_info_tip:
            parts.append(self._base_info_tip)
        if self._tags:
            parts.append("Tags: " + ", ".join(name for name, _color in self._tags))
        if self._note:
            note_preview = self._note if len(self._note) <= 180 else self._note[:179].rstrip() + "…"
            parts.append(f"Note: {note_preview}")
        tip = "\n".join(parts)
        self._info_tip = tip
        if self._spec.footer_mode == "info":
            self.setToolTip(tip)
        else:
            self.setToolTip("")
        if self._info_label is not None:
            self._info_label.setToolTip(tip)

    def set_hover_preview_frame(self, image: qtg.QImage) -> None:
        """Render a live hover-preview frame inside the clipped thumbnail surface."""
        if (
            image is None
            or image.isNull()
            or self._pressed
            or self._loading
            or not self._hovered
        ):
            return
        if self.thumb_label.is_revealing():
            self.finish_thumbnail_reveal()
        self._hover_preview_active = True
        self.thumb_label.set_live_frame(image, self._radius_plan()["thumb"])

    def stop_hover_preview(self) -> None:
        """Drop any live hover-preview frame and restore the cached static poster."""
        if not getattr(self, "_hover_preview_active", False):
            return
        self._hover_preview_active = False
        self.thumb_label.set_live_frame(None)

    def _notify_hover_preview_enter(self) -> None:
        cb = getattr(self, "_on_hover_preview_enter", None)
        if cb is None or self._pressed or self._loading or getattr(self, "_dim_dead", False):
            return
        cb(self)

    def _notify_hover_preview_leave(self) -> None:
        cb = getattr(self, "_on_hover_preview_leave", None)
        if cb is not None:
            cb(self)
        else:
            self.stop_hover_preview()

    def _maybe_rearm_hover_preview(self) -> None:
        """Re-arm hover preview when the cursor remained over the card after click/load."""
        try:
            if not self.isVisible():
                return
        except RuntimeError:
            return
        if (
            not getattr(self, "_hovered", False)
            or getattr(self, "_pressed", False)
            or getattr(self, "_loading", False)
            or getattr(self, "_dim_dead", False)
        ):
            return
        self._notify_hover_preview_enter()

    def note(self) -> str:
        """Stored user note text attached to this card."""
        return self._note

    def set_note(self, text: str) -> None:
        """Show/hide the bottom-left note badge and update hover/tooltip state."""
        clean = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if clean == self._note:
            return
        self._note = clean
        badge = getattr(self, "note_badge_label", None)
        if badge is not None:
            if clean:
                from steempeg.ui.library.note_menu import build_note_badge_pixmap

                dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
                px = int(getattr(self, "_note_badge_px", 20))
                badge.setPixmap(build_note_badge_pixmap(px, dpr))
                self._position_note_badge()
                badge.show()
                badge.raise_()
            else:
                from steempeg.ui.library.note_menu import hide_note_hover_card

                hide_note_hover_card(owner=badge)
                badge.hide()
        self.setMouseTracking(bool(getattr(self, "_thumb_peek_enabled", False) or clean))
        self._sync_metadata_tooltip()
        self.update()

    def _position_note_badge(self) -> None:
        badge = getattr(self, "note_badge_label", None)
        if badge is None:
            return
        inset = _overlay_inset(getattr(self, "_spec", None))
        th = getattr(self, "_th", 144)
        qbadge = getattr(self, "queue_index_badge", None)
        x = inset
        if qbadge is not None and not qbadge.isHidden():
            x = inset + qbadge.width() + 4
        y = th - badge.height() - inset
        badge.move(x, y)
        if self._note:
            badge.raise_()

    def _note_badge_hit(self, card_pos: qtc.QPoint) -> bool:
        badge = getattr(self, "note_badge_label", None)
        if not self._note or badge is None or not badge.isVisible():
            return False
        local = self.thumb_label.mapFrom(self, card_pos)
        return badge.geometry().adjusted(-4, -4, 4, 4).contains(local)

    def tags(self) -> tuple[tuple[str, str], ...]:
        """Assigned ``[(name, hex_color), ...]`` tag badges shown on this card."""
        return self._tags

    def set_tags(self, tags: Sequence[tuple[str, str]]) -> None:
        """Update displayed tags in place (2nd floor on Big, colored dots on Medium/Small)."""
        cleaned = tuple(
            (str(name).strip(), str(color or "#b29ae7").strip())
            for name, color in (tags or ())
            if str(name or "").strip()
        )
        if cleaned == self._tags:
            return
        self._tags = cleaned
        if self._tag_strip is not None:
            self._tag_strip.set_tags(cleaned)
            self._tag_strip.setVisible(bool(cleaned))
        if self._left_footer_layout is not None:
            if cleaned:
                self._left_footer_layout.setContentsMargins(0, 1, 0, 5)
                self._left_footer_layout.setSpacing(0)
            else:
                self._left_footer_layout.setContentsMargins(0, 2, 0, 2)
                self._left_footer_layout.setSpacing(1)
        if self._tag_dots is not None:
            self._tag_dots.set_tags(cleaned)
            self._tag_dots.setVisible(bool(cleaned))
        self._sync_metadata_tooltip()
        if self._footer_widget is not None and self._footer_widget.layout() is not None:
            self._footer_widget.layout().activate()
        self.update()

    def set_edge_role(self, role: str) -> None:
        """Shelf flush for SteempegUI: on-screen top/bottom rows square against the panel."""
        role = (role or "mid").lower()
        if role not in ("top", "mid", "bottom", "both"):
            role = "mid"
        if getattr(self, "_edge_role", None) == role:
            return
        self._edge_role = role
        self.reapply_card_style()

    def reapply_card_style(self) -> None:
        """Re-bake chrome after Settings → Visual clip-card style changes."""
        self._apply_edge_radii()
        self._apply_selection_style()

    def _radius_plan(self) -> dict[str, tuple[int, int, int, int]]:
        """Return border / thumb / footer (tl, tr, br, bl) for the active style."""
        from steempeg.ui.clip_card_style import (
            CARD_STYLE_ROUND,
            CARD_STYLE_SQUARE,
            FOOTER_SOFT_RADIUS,
            OUTER_RADIUS,
            get_clip_card_style,
        )

        style = get_clip_card_style()
        r = int(OUTER_RADIUS)
        fr = int(FOOTER_SOFT_RADIUS)

        if style == CARD_STYLE_SQUARE:
            # Square top, round bottom — every card (no shelf variation).
            return {
                "border": (0, 0, r, r),
                "thumb": (0, 0, 0, 0),
                "footer": (0, 0, fr, fr),
            }

        if style == CARD_STYLE_ROUND:
            # Fully round outer corners everywhere.
            return {
                "border": (r, r, r, r),
                "thumb": (r, r, 0, 0),
                "footer": (0, 0, fr, fr),
            }

        # STEEMPEG_UI — shelf / row edge roles (flush against panel).
        role = getattr(self, "_edge_role", "mid")
        tl = tr = br = bl = r
        if role == "both":
            tl = tr = br = bl = 0
        elif role == "top":
            tl = tr = 0
        elif role == "bottom":
            br = bl = 0
        return {
            "border": (tl, tr, br, bl),
            "thumb": (tl, tr, 0, 0),
            "footer": (0, 0, fr if bl else 0, fr if br else 0),
        }

    def _corner_radii(self) -> tuple[int, int, int, int]:
        """Return (tl, tr, br, bl) for the selection / hover border overlay."""
        return self._radius_plan()["border"]

    def _apply_edge_radii(self) -> None:
        plan = self._radius_plan()
        ttl, ttr, tbr, tbl = plan["thumb"]
        ftl, ftr, fbr, fbl = plan["footer"]
        # Stylesheet radius does NOT clip QLabel pixmaps — bake corners below.
        _ut.set_stylesheet_if_changed(self.thumb_label,
            "background-color: transparent; border: none;"
        )
        footer = getattr(self, "_footer_widget", None)
        footer_bg = _clip_footer_color()
        if footer is not None:
            _ut.set_stylesheet_if_changed(footer,
                f"QWidget {{"
                f"background-color: {footer_bg}; border: none;"
                f"border-top-left-radius: {ftl}px; border-top-right-radius: {ftr}px;"
                f"border-bottom-left-radius: {fbl}px;"
                f"border-bottom-right-radius: {fbr}px;"
                f"}}"
            )
        overlay = getattr(self, "_load_overlay", None)
        if overlay is not None:
            overlay.set_clip_radii(ttl, ttr, tbr, tbl)
        if getattr(self, "_hover_preview_active", False):
            self.thumb_label.update_live_radii((ttl, ttr, tbr, tbl))
        self._refresh_clipped_thumb()

    def _refresh_clipped_thumb(self) -> None:
        """Re-bake thumbnail with current corner radii for the active ClipCard style."""
        ttl, ttr, tbr, tbl = self._radius_plan()["thumb"]
        tw = getattr(self, "_tw", 254)
        th = getattr(self, "_th", 144)
        raw = getattr(self, "_thumb_raw", None)
        key = (raw.cacheKey() if raw is not None and not raw.isNull() else None,
               tw, th, ttl, ttr, tbr, tbl)
        if key[0] is None:
            key += (_clip_plate_color(),)
        if getattr(self, "_clipped_thumb_key", None) == key:
            return
        self._clipped_thumb_key = key
        if raw is None or raw.isNull():
            # Empty well still needs a dark plate matching the style.
            self.thumb_label.setPixmap(self._thumbnail_plate())
            return
        self.thumb_label.setPixmap(
            _clip_pixmap_to_corners(
                raw,
                float(ttl),
                float(ttr),
                float(tbr),
                float(tbl),
                w=tw,
                h=th,
            )
        )

    def _thumbnail_plate(self) -> qtg.QPixmap:
        tw, th = self._tw, self._th
        dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
        ttl, ttr, tbr, tbl = self._radius_plan()["thumb"]
        plate = qtg.QPixmap(round(tw * dpr), round(th * dpr))
        plate.setDevicePixelRatio(dpr)
        plate.fill(qtc.Qt.GlobalColor.transparent)
        path = _asymmetric_round_rect(
            float(tw), float(th), ttl, ttr, tbr, tbl, inset=1.0
        )
        painter = qtg.QPainter(plate)
        painter.setRenderHint(qtg.QPainter.RenderHint.Antialiasing)
        painter.fillPath(path, qtg.QColor(_clip_plate_color()))
        painter.end()
        return plate

    def reveal_thumbnail(self, delay_ms: int = 0) -> None:
        if self.has_thumbnail() and not self._thumbnail_revealed:
            self._thumbnail_revealed = True
            self.thumb_label.reveal(self._thumbnail_plate(), delay_ms)

    def finish_thumbnail_reveal(self) -> None:
        self.thumb_label._finish_reveal()

    def reveal_card(self, delay_ms: int = 0) -> None:
        if self._card_revealed:
            return
        self._card_revealed = True
        veil = _CardRevealVeil(self, on_finished=self._on_card_reveal_finished)
        veil.setGeometry(0, 0, self._cw, self._ch)
        veil.show()
        veil.raise_()
        self._reveal_veil = veil
        veil.start(delay_ms)

    def finish_card_reveal(self) -> None:
        veil = getattr(self, "_reveal_veil", None)
        if veil is not None:
            veil.finish()

    def _on_card_reveal_finished(self, veil: _CardRevealVeil) -> None:
        if getattr(self, "_reveal_veil", None) is veil:
            self._reveal_veil = None
        try:
            veil.hide()
            veil.deleteLater()
        except RuntimeError:
            pass

    def is_revealing(self) -> bool:
        veil = getattr(self, "_reveal_veil", None)
        return bool(
            self.thumb_label.is_revealing()
            or (veil is not None and veil.is_revealing())
        )

    def finish_reveals(self) -> None:
        self.finish_thumbnail_reveal()
        self.finish_card_reveal()

    def set_queue_badge(
        self,
        queue_index: Optional[int] = None,
        queue_color: Optional[str] = None,
        *,
        membership: Optional[Sequence[tuple[int, Optional[str]]]] = None,
    ) -> None:
        """Show/hide the queue # overlay (bottom-left; game icon stays top-left).

        When ``membership`` has more than one entry (same clip queued N times),
        the digit cycles ~1/s through each job's ``queue_index`` (and status colour).
        """
        badge = getattr(self, "queue_index_badge", None)
        icon = getattr(self, "icon_label", None)
        if badge is None:
            return
        # Game avatar always stays in the top-left corner.
        if icon is not None:
            icon.move(8, 8)

        entries: list[tuple[int, str]] = []
        if membership is not None:
            for raw_idx, raw_color in membership:
                try:
                    idx = int(raw_idx)
                except (TypeError, ValueError):
                    continue
                if idx <= 0:
                    continue
                entries.append((idx, (raw_color or "#ffcc00")))
        elif queue_index is not None:
            try:
                idx = int(queue_index)
            except (TypeError, ValueError):
                idx = 0
            if idx > 0:
                entries.append((idx, queue_color or "#ffcc00"))

        if not entries:
            self._stop_queue_badge_cycle()
            self._queue_badge_entries = []
            badge.hide()
            self._position_note_badge()
            return

        prev = getattr(self, "_queue_badge_entries", None) or []
        same_indices = [e[0] for e in prev] == [e[0] for e in entries]
        self._queue_badge_entries = entries
        if not same_indices:
            self._queue_badge_cycle_i = 0

        self._paint_queue_badge_frame()
        if len(entries) > 1:
            self._ensure_queue_badge_cycle()
        else:
            self._stop_queue_badge_cycle()

    def _paint_queue_badge_frame(self) -> None:
        badge = getattr(self, "queue_index_badge", None)
        entries = getattr(self, "_queue_badge_entries", None) or []
        if badge is None or not entries:
            return
        from steempeg.ui.queue_card_shared import status_dot_style

        i = int(getattr(self, "_queue_badge_cycle_i", 0) or 0) % len(entries)
        idx, color = entries[i]
        badge.setText(str(idx))
        qb = getattr(self, "_spec", None).queue_badge if getattr(self, "_spec", None) else 26
        th = getattr(self, "_th", 144)
        _ut.set_stylesheet_if_changed(badge, status_dot_style(color, size=qb))
        # Bottom-left of the thumbnail, clear of the FG/CLIP tag on the right.
        inset = _overlay_inset(getattr(self, "_spec", None))
        badge.move(inset, th - qb - inset)
        badge.show()
        badge.raise_()
        self._position_note_badge()

    def _ensure_queue_badge_cycle(self) -> None:
        timer = getattr(self, "_queue_badge_timer", None)
        if timer is None:
            timer = qtc.QTimer(self)
            timer.setInterval(_QUEUE_BADGE_CYCLE_MS)
            timer.timeout.connect(self._on_queue_badge_cycle_tick)
            self._queue_badge_timer = timer
        if not timer.isActive():
            timer.start()

    def _stop_queue_badge_cycle(self) -> None:
        timer = getattr(self, "_queue_badge_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._queue_badge_cycle_i = 0

    def _on_queue_badge_cycle_tick(self) -> None:
        entries = getattr(self, "_queue_badge_entries", None) or []
        if len(entries) <= 1:
            self._stop_queue_badge_cycle()
            return
        self._queue_badge_cycle_i = (
            int(getattr(self, "_queue_badge_cycle_i", 0) or 0) + 1
        ) % len(entries)
        try:
            self._paint_queue_badge_frame()
        except RuntimeError:
            self._stop_queue_badge_cycle()

    def set_loading(self, loading: bool, *, percent: int | None = None) -> None:
        """Show a spinner on the thumbnail while this clip opens in the player."""
        was_loading = bool(getattr(self, "_loading", False))
        self._loading = bool(loading)
        overlay = getattr(self, "_load_overlay", None)
        if overlay is None:
            if was_loading and not self._loading and getattr(self, "_hovered", False):
                self._maybe_rearm_hover_preview()
            return
        if self._loading:
            self._notify_hover_preview_leave()
            # During press animation the thumbnail parent is temporarily hidden.
            # Prepare the live overlay now; it appears when the animation restores
            # the children, without cancelling a held click or snapping the scale.
            overlay.setGeometry(0, 0, self.thumb_label.width(), self.thumb_label.height())
            ttl, ttr, tbr, tbl = self._radius_plan()["thumb"]
            overlay.set_clip_radii(ttl, ttr, tbr, tbl)
            # Always show a live % (0 until probe/mpv/remux reports). None hid the label.
            overlay.start(percent=0 if percent is None else percent)
            overlay.raise_()
            veil = getattr(self, "_dim_veil", None)
            if veil is not None:
                veil.hide()
            border = getattr(self, "_border_overlay", None)
            if border is not None:
                border.raise_()
        else:
            overlay.stop()
            self._sync_unavailable_dim()
            if was_loading and getattr(self, "_hovered", False):
                self._maybe_rearm_hover_preview()

    def set_loading_progress(self, percent: int | None) -> None:
        overlay = getattr(self, "_load_overlay", None)
        if overlay is None or not getattr(self, "_loading", False):
            return
        overlay.set_progress(percent)
        overlay.repaint()

    def is_loading(self) -> bool:
        return bool(getattr(self, "_loading", False))

    def set_date_footer(self, text: str) -> None:
        """Update the muted date/duration strip without rebuilding the card."""
        lbl = getattr(self, "date_lbl", None)
        if lbl is None:
            return
        raw = text or ""
        self._raw_date_str = raw
        if getattr(self, "_spec", None) is not None and self._spec.footer_mode == "compact":
            lbl.setToolTip(raw)
            lbl.setText(_format_compact_meta(raw))
        elif getattr(self, "_spec", None) is not None and self._spec.footer_mode == "info":
            lbl.setText(raw)
            cur_title = (
                (self.title_lbl.text() or "").strip() if hasattr(self, "title_lbl") else ""
            )
            self._base_info_tip = f"{cur_title}\n{raw}".strip()
            self._sync_metadata_tooltip()
        else:
            lbl.setText(raw)

    def set_title(self, text: str) -> None:
        """Update the game-name marquee without rebuilding the card."""
        lbl = getattr(self, "title_lbl", None)
        if lbl is None:
            return
        clean = (text or "").strip()
        lbl.setText(clean)
        if getattr(self, "_spec", None) is not None and self._spec.footer_mode == "info":
            self._base_info_tip = f"{clean}\n{getattr(self, '_raw_date_str', '')}".strip()
            self._sync_metadata_tooltip()

    def set_game_icon(self, icon_path: str, *, force_circle: bool = False) -> None:
        """Swap the corner game logo without rebuilding the card."""
        lbl = getattr(self, "icon_label", None)
        if lbl is None:
            return
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import get_icon_shape, shaped_game_icon_pixmap
        from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE
        from steempeg.ui.icon_utils import apply_square_icon

        icon_px = getattr(getattr(self, "_spec", None), "icon_px", 32) or 32
        pix_path = icon_path if icon_path and os.path.exists(icon_path) else get_resource_path(
            "unknown_icon.png"
        )
        use_force_circle = bool(force_circle) or (
            pix_path and os.path.basename(pix_path).lower() == "unknown_icon.png"
        )
        shape = ICON_SHAPE_CIRCLE if use_force_circle else get_icon_shape()
        if pix_path and os.path.exists(pix_path):
            src = qtg.QPixmap(pix_path)
            shaped = shaped_game_icon_pixmap(src, icon_px, shape) if not src.isNull() else None
            apply_square_icon(lbl, shaped, icon_px)
        else:
            apply_square_icon(lbl, None, icon_px)

    def set_health_color(self, health_color: Optional[str]) -> None:
        """Update or lazily create the top-right health dot without rebuilding the card."""
        if not health_color:
            dot = getattr(self, "health_dot", None)
            if dot is not None:
                dot.hide()
            return
        hd = self._spec.health_dot
        plate = _ut.active_palette().bg_clip_card_plate
        tw = self.thumb_label.width() or getattr(self, "_tw", self._spec.thumb_w)
        inset = _overlay_inset(self._spec)
        dot = getattr(self, "health_dot", None)
        if dot is None:
            dot = qtw.QLabel(self.thumb_label)
            dot.setFixedSize(hd, hd)
            self.health_dot = dot
        dot.move(tw - hd - inset, inset)
        _ut.set_stylesheet_if_changed(
            dot,
            f"background-color: {health_color};"
            f"border: 2px solid {plate};"
            f"border-radius: {hd // 2}px;",
        )
        dot.show()
        dot.raise_()
        self._sync_unavailable_dim()

    def set_unavailable(self, *, dead: bool | None = None, no_preview: bool | None = None) -> None:
        """Dim dead / empty-thumb cards without relying on Qt disabled look."""
        if dead is not None:
            self._dim_dead = bool(dead)
        if no_preview is not None:
            self._dim_no_preview = bool(no_preview)
        self._sync_unavailable_dim()

    def _sync_unavailable_dim(self) -> None:
        dim = not getattr(self, "_loading", False) and bool(
            getattr(self, "_dim_dead", False) or getattr(self, "_dim_no_preview", False)
        )
        veil = getattr(self, "_dim_veil", None)
        if veil is None:
            return
        if dim:
            veil.show()
            veil.raise_()
            border = getattr(self, "_border_overlay", None)
            if border is not None:
                border.raise_()
        else:
            veil.hide()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)
        # Never leave an opacity effect (legacy) — it ghosts the sort-key text.
        if self.graphicsEffect() is not None:
            self.setGraphicsEffect(None)
        if getattr(self, "_context_lit", False):
            self._sync_context_chrome()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)

    def set_selected(self, selected: bool) -> None:
        selected = bool(selected)
        # Tab hide / stack swap can skip leaveEvent — hover ring then sticks forever.
        hover_dirty = False
        if not self.underMouse() and self._hovered:
            self._hovered = False
            hover_dirty = True
            if getattr(self, "_thumb_peek_enabled", False):
                self._set_thumb_hover(False)
        if self._selected == selected:
            if hover_dirty:
                self._apply_selection_style()
            return
        self._selected = selected
        self._apply_selection_style()
        self._refresh_press_snapshot()

    def _refresh_press_snapshot(self) -> None:
        """Re-grab the press snapshot so a mid-press selection change shows at once."""
        if self._press_snapshot is None:
            return
        hidden = list(self._press_hidden_children)
        for child in hidden:
            try:
                child.setVisible(True)
            except RuntimeError:
                pass
        self._sync_unavailable_dim()
        self._press_snapshot = None
        self._press_snapshot = self.grab()
        for child in hidden:
            try:
                child.setVisible(False)
            except RuntimeError:
                pass
        self.update()

    def clear_chrome_hover(self) -> None:
        """Drop hover / thumb-peek chrome (tab switch, selection clear)."""
        self._notify_hover_preview_leave()
        dirty = bool(self._hovered)
        self._hovered = False
        if getattr(self, "_thumb_peek_enabled", False):
            self._set_thumb_hover(False)
        if dirty or self._selected:
            self._apply_selection_style()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        rect = self.rect()
        for attr in ("_border_overlay", "_dim_veil", "_reveal_veil"):
            overlay = getattr(self, attr, None)
            if overlay is not None:
                overlay.setGeometry(rect)

    def hideEvent(self, event) -> None:  # noqa: N802
        badge = getattr(self, "note_badge_label", None)
        if badge is not None:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=badge)
        if self._pressed:
            self._finish_press()
        self.finish_reveals()
        self.clear_chrome_hover()
        repaint_widget_margin(self)
        super().hideEvent(event)

    def has_thumbnail(self) -> bool:
        return self._thumb_raw is not None

    def set_thumbnail(
        self, thumb_path: str, *, animate: bool = False, delay_ms: int = 0,
    ) -> None:
        if thumb_path:
            self._set_thumbnail_pixmap(qtg.QPixmap(thumb_path), animate, delay_ms)

    def set_thumbnail_image(
        self, image: qtg.QImage, *, animate: bool = False, delay_ms: int = 0,
    ) -> None:
        self._set_thumbnail_pixmap(qtg.QPixmap.fromImage(image), animate, delay_ms)

    def _set_thumbnail_pixmap(self, pixmap: qtg.QPixmap, animate: bool, delay_ms: int) -> None:
        if pixmap.isNull():
            return
        reveal = animate and not self.has_thumbnail()
        self._thumb_raw = self._scaled_thumbnail(pixmap)
        self._refresh_clipped_thumb()
        if reveal:
            self.reveal_thumbnail(delay_ms)
        self._dim_no_preview = False
        self._sync_unavailable_dim()

    def _scaled_thumbnail(self, pixmap: qtg.QPixmap) -> qtg.QPixmap:
        dpr = self.devicePixelRatioF()
        scaled = pixmap.scaled(
            round(self._tw * dpr), round(self._th * dpr),
            qtc.Qt.KeepAspectRatioByExpanding, qtc.Qt.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(dpr)
        return scaled

    def enterEvent(self, event) -> None:
        self._hovered = True
        self._apply_selection_style()
        if getattr(self, "_thumb_peek_enabled", False):
            pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
            self._set_thumb_hover(self.thumb_label.geometry().contains(pos))
        self._notify_hover_preview_enter()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._notify_hover_preview_leave()
        badge = getattr(self, "note_badge_label", None)
        if badge is not None:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=badge)
        # With grabMouse (press-scale), leaving the tile must not cancel the press —
        # release still arrives on this widget (same as ScreenshotPhoto).
        if self._pressed and self.mouseGrabber() is not self:
            self._finish_press()
        if getattr(self, "_thumb_peek_enabled", False):
            self._set_thumb_hover(False)
        self._apply_selection_style()
        repaint_widget_margin(self)
        super().leaveEvent(event)

    def mouseMoveEvent(self, event: qtc.QMouseEvent) -> None:
        if self._pressed:
            inside = self.rect().contains(event.position().toPoint())
            if inside != self._press_inside:
                self._press_inside = inside
                self._animate_press_to(float(CARD_PRESS_SCALE) if inside else 1.0)
            event.accept()
            return
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        if self._note:
            from steempeg.ui.library.note_menu import (
                hide_note_hover_card,
                show_note_hover_card,
            )

            badge = self.note_badge_label
            if self._note_badge_hit(pos):
                show_note_hover_card(badge, self._note)
            else:
                hide_note_hover_card(owner=badge)
        if getattr(self, "_thumb_peek_enabled", False):
            self._set_thumb_hover(self.thumb_label.geometry().contains(pos))
        super().mouseMoveEvent(event)

    def _set_thumb_hover(self, over: bool) -> None:
        if not getattr(self, "_thumb_peek_enabled", False):
            return
        if bool(over) == bool(getattr(self, "_thumb_hovering", False)):
            return
        self._thumb_hovering = bool(over)
        timer = getattr(self, "_peek_timer", None)
        if over:
            if timer is not None:
                timer.start()
            return
        if timer is not None:
            timer.stop()
        self._fade_thumb_plaques_in()

    def _thumb_plaque_widgets(self) -> list[qtw.QWidget]:
        out: list[qtw.QWidget] = []
        for attr in (
            "icon_label",
            "badge_label",
            "health_dot",
            "queue_index_badge",
            "note_badge_label",
            "status_badge_label",
        ):
            w = getattr(self, attr, None)
            if w is not None and w.isVisible():
                out.append(w)
        return out

    def _stop_peek_fade(self) -> None:
        group = getattr(self, "_peek_fade_group", None)
        if group is not None:
            try:
                group.stop()
            except RuntimeError:
                pass
        self._peek_fade_group = None

    def _animate_plaque_opacity(self, widgets: list[qtw.QWidget], end: float) -> None:
        self._stop_peek_fade()
        if not widgets:
            return
        group = qtc.QParallelAnimationGroup(self)
        for w in widgets:
            eff = w.graphicsEffect()
            if not isinstance(eff, qtw.QGraphicsOpacityEffect):
                eff = qtw.QGraphicsOpacityEffect(w)
                w.setGraphicsEffect(eff)
            start = float(eff.opacity())
            anim = qtc.QPropertyAnimation(eff, b"opacity", group)
            anim.setDuration(_THUMB_PEEK_FADE_MS)
            anim.setStartValue(start)
            anim.setEndValue(float(end))
            anim.setEasingCurve(qtc.QEasingCurve.Type.InOutQuad)
            group.addAnimation(anim)
        self._peek_fade_group = group
        group.start()

    def _fade_thumb_plaques_out(self) -> None:
        if not getattr(self, "_thumb_hovering", False):
            return
        targets = self._thumb_plaque_widgets()
        self._peek_targets = list(targets)
        if not targets:
            return
        self._thumb_overlays_peeked = True
        self._animate_plaque_opacity(targets, 0.0)

    def _fade_thumb_plaques_in(self) -> None:
        targets = list(getattr(self, "_peek_targets", None) or [])
        if not targets:
            targets = self._thumb_plaque_widgets()
        self._thumb_overlays_peeked = False
        self._peek_targets = []
        if not targets:
            return
        self._animate_plaque_opacity(targets, 1.0)

    def set_context_target(self, lit: bool) -> None:
        """Light this card while the context menu was opened on it."""
        lit = bool(lit)
        if bool(getattr(self, "_context_lit", False)) == lit:
            return
        self._context_lit = lit
        if not lit:
            self._context_blink = False
        self._apply_selection_style()

    def set_context_blink(self, blinking: bool) -> None:
        """Breathe the outline while this card would be added to the queue."""
        blinking = bool(blinking) and bool(getattr(self, "_context_lit", False))
        if bool(getattr(self, "_context_blink", False)) == blinking:
            return
        self._context_blink = blinking
        self._sync_context_chrome()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)

    def pulse_locate_highlight(self, duration_ms: int = 1100) -> None:
        """Briefly pulse this card's border to highlight it after a jump."""
        self._locate_pulse = True
        self._apply_selection_style()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)
        timer = getattr(self, "_locate_pulse_timer", None)
        if timer is None:
            timer = qtc.QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._end_locate_pulse)
            self._locate_pulse_timer = timer
        timer.start(max(100, int(duration_ms)))

    def _end_locate_pulse(self) -> None:
        """Stop the temporary locate highlight and restore normal card border."""
        self._locate_pulse = False
        self._apply_selection_style()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)

    def _stop_context_blink(self) -> None:
        """Restore the border without changing the card's contents."""
        anim = getattr(self, "_context_blink_anim", None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._context_blink_anim = None
        self._context_blink_mode = None
        effect = self._border_overlay.graphicsEffect()
        if isinstance(effect, qtw.QGraphicsOpacityEffect):
            effect.setOpacity(1.0)

    def _sync_context_chrome(self) -> None:
        """Breathe the target outline while Add to queue is hovered or locate-pulsing."""
        border = self._border_overlay
        context_blinking = bool(getattr(self, "_context_lit", False)) and bool(
            getattr(self, "_context_blink", False)
        )
        locate_pulsing = bool(getattr(self, "_locate_pulse", False)) and not context_blinking
        mode = "context" if context_blinking else ("locate" if locate_pulsing else None)
        if mode is None:
            self._stop_context_blink()
        elif (
            getattr(self, "_context_blink_anim", None) is None
            or getattr(self, "_context_blink_mode", None) != mode
        ):
            self._stop_context_blink()
            effect = border.graphicsEffect()
            if not isinstance(effect, qtw.QGraphicsOpacityEffect):
                effect = qtw.QGraphicsOpacityEffect(border)
                border.setGraphicsEffect(effect)
            anim = qtc.QPropertyAnimation(effect, b"opacity", border)
            if mode == "locate":
                anim.setDuration(550)
                anim.setStartValue(1.0)
                anim.setKeyValueAt(0.5, 0.4)
                anim.setEndValue(1.0)
            else:
                anim.setDuration(1400)
                anim.setStartValue(1.0)
                anim.setKeyValueAt(0.5, 0.35)
                anim.setEndValue(1.0)
            anim.setEasingCurve(qtc.QEasingCurve.Type.InOutSine)
            anim.setLoopCount(-1)
            anim.start()
            self._context_blink_anim = anim
            self._context_blink_mode = mode
        border.raise_()

    def _apply_selection_style(self) -> None:
        from steempeg.ui.pro_appearance import accent_color

        _, _, idle_border = _ut.clip_card_chrome()
        if getattr(self, "_context_lit", False):
            border_w = 3.0
            border_color = "#ffffff" if self._selected else accent_color("#b29ae7")
        elif getattr(self, "_locate_pulse", False):
            border_w = 3.5
            border_color = "#ffffff" if self._selected else accent_color("#b29ae7")
        elif self._selected:
            border_w = 3.0
            border_color = accent_color("#b29ae7")
        elif self._hovered:
            border_w = 2.0
            border_color = accent_color("#7a6aa8")
        else:
            border_w = 2.0
            border_color = accent_color(idle_border)
        self._border_overlay.set_border(border_w, border_color, self._corner_radii())
        self._sync_context_chrome()
        reveal_veil = getattr(self, "_reveal_veil", None)
        if reveal_veil is not None:
            reveal_veil.raise_()
        repaint_widget_margin(self)

    def mousePressEvent(self, event: qtc.QMouseEvent) -> None:
        self._notify_hover_preview_leave()
        badge = getattr(self, "note_badge_label", None)
        if badge is not None:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=badge)
        if event.button() == qtc.Qt.MouseButton.RightButton and self._on_right_click is not None:
            self._on_right_click(event)
            event.accept()
            return
        if event.button() == qtc.Qt.MouseButton.LeftButton:
            self._begin_press(event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: qtc.QMouseEvent) -> None:
        if event.button() == qtc.Qt.MouseButton.LeftButton and self._pressed:
            activate = self.rect().contains(event.position().toPoint())
            modifiers = self._press_modifiers
            self._finish_press()
            if activate and self._on_left_click is not None:
                click = qtg.QMouseEvent(
                    event.type(), event.position(), event.globalPosition(),
                    event.button(), event.buttons(), modifiers,
                )
                self._on_left_click(click)
            if activate and getattr(self, "_hovered", False):
                qtc.QTimer.singleShot(0, self._maybe_rearm_hover_preview)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def begin_external_press(self, global_pos, modifiers=qtc.Qt.NoModifier) -> None:
        """Continue a press delivered to a lazily materialized grid item."""
        self._begin_press(modifiers)

    def paintEvent(self, event) -> None:  # noqa: N802
        snap = getattr(self, "_press_snapshot", None)
        if snap is not None and not snap.isNull():
            p = qtg.QPainter(self)
            p.setRenderHint(qtg.QPainter.RenderHint.SmoothPixmapTransform, True)
            scale = float(getattr(self, "_press_scale", 1.0))
            # Same center-scale path as ScreenshotPhoto.paintEvent.
            if abs(scale - 1.0) > 0.001:
                cx = self.width() / 2.0
                cy = self.height() / 2.0
                p.translate(cx, cy)
                p.scale(scale, scale)
                p.translate(-cx, -cy)
            p.drawPixmap(
                qtc.QRectF(0.0, 0.0, float(self.width()), float(self.height())),
                snap,
                qtc.QRectF(snap.rect()),
            )
            p.end()
            return
        super().paintEvent(event)

    def _begin_press_paint_mode(self) -> None:
        """Snapshot the composite card, then paint the scale ourselves."""
        if self._press_snapshot is not None and not self._press_snapshot.isNull():
            return
        self._press_snapshot = self.grab()
        hidden: list[qtw.QWidget] = []
        for child in self.children():
            if isinstance(child, qtw.QWidget) and child.isVisible():
                hidden.append(child)
                child.setVisible(False)
        self._press_hidden_children = hidden
        self.update()
        repaint_widget_margin(self)

    def _end_press_paint_mode(self) -> None:
        self._press_snapshot = None
        for child in self._press_hidden_children:
            try:
                child.setVisible(True)
            except RuntimeError:
                pass
        self._press_hidden_children = []
        self._sync_unavailable_dim()
        self.update()
        repaint_widget_margin(self)

    def _begin_press(self, modifiers=qtc.Qt.NoModifier) -> None:
        # Mirror ScreenshotPhoto: animate 1.0 → CARD_PRESS_SCALE (no snap / min-peek).
        self.finish_reveals()
        self._pressed = True
        self._press_modifiers = modifiers
        self._press_inside = True
        self._begin_press_paint_mode()
        self._animate_press_to(float(CARD_PRESS_SCALE))
        self.grabMouse()

    def _finish_press(self) -> None:
        if not self._pressed:
            return
        self._pressed = False
        if self.mouseGrabber() is self:
            self.releaseMouse()
        self._animate_press_to(1.0)

    def _animate_press_to(self, target: float) -> None:
        """Whole-card press scale — same timing/easing as ScreenshotPhoto._animate_to."""
        anim = getattr(self, "_press_anim", None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._press_anim = None
        start = float(getattr(self, "_press_scale", 1.0))
        target = float(target)
        if abs(start - target) < 0.01:
            self._press_scale = target
            self.update()
            if abs(target - 1.0) < 0.01 and not self._pressed:
                self._end_press_paint_mode()
            return
        anim = qtc.QVariantAnimation(self)
        anim.setStartValue(start)
        anim.setEndValue(target)
        anim.setDuration(int(CARD_PRESS_DURATION_MS))
        anim.setEasingCurve(
            qtc.QEasingCurve.Type.OutCubic
            if target >= start
            else qtc.QEasingCurve.Type.InCubic
        )
        anim.valueChanged.connect(self._on_press_scale)
        anim.finished.connect(self._on_press_anim_finished)
        self._press_anim = anim
        anim.start()

    def _on_press_scale(self, value) -> None:
        self._press_scale = float(value)
        self.update()
        repaint_widget_margin(self)

    def _on_press_anim_finished(self) -> None:
        self._press_anim = None
        if abs(float(getattr(self, "_press_scale", 1.0)) - 1.0) < 0.01 and not self._pressed:
            self._end_press_paint_mode()
