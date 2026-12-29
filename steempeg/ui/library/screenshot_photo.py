"""Screenshot tiles — Size ladder × ClipCard language.

Medium = classic Screenshots photo (~168×142). Big ≈ Clips Big (time + size).
Small ≈ Clips Small (thumb logo + marquee title + info). List → v51.
"""
from __future__ import annotations

from collections import OrderedDict
import os
from typing import Callable, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPixmap,
)
from PySide6.QtWidgets import QLabel, QWidget

from steempeg.ui.pro_appearance import accent_qcolor

from steempeg.infra.paths import get_resource_path
from steempeg.ui import design_tokens as tok
from steempeg.ui.design_tokens import CARD_PRESS_DURATION_MS, CARD_PRESS_SCALE
from steempeg.ui.library.card_sizes import (
    DEFAULT_SCREENSHOTS_CARD_SIZE,
    screenshot_card_size_spec,
)
from steempeg.ui.widgets.overflow_marquee import OverflowMarqueeLabel
from steempeg.ui.widgets.press_feedback import repaint_widget_margin
from steempeg.ui.widgets.tag_strip_marquee import TagDotsWidget

# ClipCard accent family
_ACCENT = QColor("#b29ae7")
_ACCENT_HOVER = QColor("#7a6aa8")
_ACCENT_OPENED = QColor("#d4c4f5")
_IDLE_BORDER = QColor("#444444")
# Steempeg-shot idle identity (not selection — keep selection ring dominant).
_STEEMPEG_IDLE_BORDER = QColor("#8b7ab8")
_STEEMPEG_META_FG = QColor("#b29ae7")
_STEEMPEG_IMG_WASH = QColor(178, 154, 231, 18)  # #b29ae7 @ ~7%
_STEEMPEG_FOOTER_WASH = QColor(178, 154, 231, 36)  # footer a bit stronger


def _photo_chrome() -> tuple[QColor, QColor, QColor]:
    from steempeg.ui import ui_theme as ut

    footer, plate, idle = ut.clip_card_chrome()
    return QColor(plate), QColor(footer), QColor(idle)


_TITLE_FG = QColor("#e0e0e0")
_META_FG = QColor("#888888")

# Legacy aliases = Medium (stock Screenshots before Size ladder).
_MED = screenshot_card_size_spec(DEFAULT_SCREENSHOTS_CARD_SIZE)
_W = _MED.card_w
_IMG_H = _MED.thumb_h
_FOOTER_H = _MED.footer_h
_H = _MED.card_h
SCREENSHOT_PHOTO_W = _W
SCREENSHOT_PHOTO_H = _H
SCREENSHOT_PHOTO_SIZE = QSize(_W, _H)
_RADIUS = 10.0
_TITLE_GAP = 3
_ICON_GAP = 5
_SOURCE_ICON_PX = 14
_SOURCE_ICON_GAP = 4
_DRAG_SLOP = 6
_INFO_PX = 14

_THUMB_FADE_MS = 140
_GAME_ICON_CACHE_MAX = 256
_THUMB_PIXMAP_CACHE_MAX = 200

_source_icon_cache: dict[str, QPixmap] = {}
_game_icon_cache: OrderedDict[tuple[str, int, float, str], QPixmap] = OrderedDict()
_thumb_pixmap_cache: OrderedDict[tuple[str, int, int, float], QPixmap] = OrderedDict()


def clear_screenshot_photo_caches() -> None:
    """Clear bounded icon/thumbnail pixmap caches (used by tests and theme reloads)."""
    _source_icon_cache.clear()
    _game_icon_cache.clear()
    _thumb_pixmap_cache.clear()


def _scaled_thumb_cache_put(key: tuple[str, int, int, float], pix: QPixmap) -> None:
    _thumb_pixmap_cache[key] = pix
    _thumb_pixmap_cache.move_to_end(key)
    while len(_thumb_pixmap_cache) > _THUMB_PIXMAP_CACHE_MAX:
        _thumb_pixmap_cache.popitem(last=False)


def _game_icon_cache_put(key: tuple[str, int, float, str], pix: QPixmap) -> None:
    _game_icon_cache[key] = pix
    _game_icon_cache.move_to_end(key)
    while len(_game_icon_cache) > _GAME_ICON_CACHE_MAX:
        _game_icon_cache.popitem(last=False)


def _build_scaled_thumb_pixmap(
    source: QPixmap,
    logical_w: int,
    logical_h: int,
    dpr: float,
) -> QPixmap:
    """Cover-scale and center-crop a thumbnail once at physical widget DPR."""
    if source.isNull() or logical_w <= 0 or logical_h <= 0:
        return QPixmap()
    dpr_val = round(max(1.0, float(dpr or 1.0)), 2)
    phys_w = max(1, int(round(logical_w * dpr_val)))
    phys_h = max(1, int(round(logical_h * dpr_val)))
    scaled = source.scaled(
        phys_w,
        phys_h,
        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
        Qt.TransformationMode.SmoothTransformation,
    )
    if scaled.isNull():
        return QPixmap()
    if scaled.width() != phys_w or scaled.height() != phys_h:
        cx = max(0, (scaled.width() - phys_w) // 2)
        cy = max(0, (scaled.height() - phys_h) // 2)
        scaled = scaled.copy(
            QRect(cx, cy, min(phys_w, scaled.width()), min(phys_h, scaled.height()))
        )
    scaled.setDevicePixelRatio(dpr_val)
    return scaled


def _load_source_icon(source: str, dpr: float = 1.0) -> QPixmap:
    """Bundled Steam / Steempeg logo for the footer meta row."""
    key = "steam" if (source or "").strip().lower() == "steam" else "steempeg"
    dpr = max(1.0, float(dpr or 1.0))
    cache_key = f"{key}@{_SOURCE_ICON_PX}@{dpr:.2f}"
    cached = _source_icon_cache.get(cache_key)
    if cached is not None and not cached.isNull():
        return cached
    pix = QPixmap()
    if key == "steempeg":
        try:
            from steempeg.ui.icon_utils import app_logo_pixmap

            pix = app_logo_pixmap(_SOURCE_ICON_PX, dpr=dpr)
        except Exception:
            pix = QPixmap()
    if pix.isNull():
        name = "steam.png" if key == "steam" else "logo.png"
        path = get_resource_path(name)
        if path and os.path.isfile(path):
            raw = QPixmap(path)
            if not raw.isNull():
                pix = raw.scaled(
                    int(_SOURCE_ICON_PX * dpr),
                    int(_SOURCE_ICON_PX * dpr),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                pix.setDevicePixelRatio(dpr)
    if not pix.isNull():
        _source_icon_cache[cache_key] = pix
    return pix


class ScreenshotPhoto(QWidget):
    """Photo card: rounded thumb + ClipCard-style footer (Size-aware)."""

    def __init__(
        self,
        thumb_path: str = "",
        *,
        title: str = "",
        subtitle: str = "",
        game_icon_path: str = "",
        card_size: str | None = None,
        info_tip: str = "",
        on_left_click: Optional[Callable[[QMouseEvent], None]] = None,
        on_right_click: Optional[Callable[[QMouseEvent], None]] = None,
        on_activate: Optional[Callable[[], None]] = None,
        on_drag_over: Optional[Callable[[QPoint], None]] = None,
        source: str = "steempeg",
        tags: tuple[tuple[str, str], ...] | list[tuple[str, str]] = (),
        note: str = "",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self._on_left_click = on_left_click
        self._on_right_click = on_right_click
        self._on_activate = on_activate
        self._on_drag_over = on_drag_over
        self._title = (title or "").strip()
        self._subtitle = (subtitle or "").strip()
        self._info_tip = (info_tip or "").strip()
        self._base_info_tip = self._info_tip
        self._tags: tuple[tuple[str, str], ...] = ()
        self._note: str = ""
        self._tag_dots: TagDotsWidget | None = None
        self._source = self._normalize_source(source)
        self._spec = screenshot_card_size_spec(card_size)
        self._w = int(self._spec.card_w)
        self._h = int(self._spec.card_h)
        self._img_h = int(self._spec.thumb_h)
        self._footer_h = int(self._spec.footer_h)
        self._pix = QPixmap()
        self._thumb_path = ""
        self._scaled_pix = QPixmap()
        self._scaled_key: tuple[str, int, int, float] | None = None
        self._thumb_alpha = 1.0
        self._thumb_fade_anim: QVariantAnimation | None = None
        self._icon = QPixmap()
        self._icon_path = ""
        self._info_pix = QPixmap()
        self._title_marquee: OverflowMarqueeLabel | None = None
        self._info_btn: QLabel | None = None
        self._hovered = False
        self._pressed = False
        self._selected = False
        self._opened = False
        self._scale = 1.0
        self._press_pos: QPoint | None = None
        self._dragged = False
        self._anim: QVariantAnimation | None = None
        self.setFixedSize(self._w, self._h)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setMouseTracking(True)
        if self._spec.footer_mode == "info":
            tip = self._info_tip or f"{self._title}\n{self._subtitle}".strip()
            self.setToolTip(tip)
            self._load_info_glyph()
            self._build_info_footer_widgets(tip)
        if thumb_path:
            self.set_thumbnail(thumb_path)
        if game_icon_path:
            self.set_game_icon(game_icon_path)
        if tags:
            self.set_tags(tags)
        if note:
            self.set_note(note)

    def _load_info_glyph(self) -> None:
        try:
            from steempeg.ui.icon_assets import title_bar_info_pixmap

            self._info_pix = title_bar_info_pixmap("#b29ae7", _INFO_PX)
        except Exception:
            self._info_pix = QPixmap()

    def _build_info_footer_widgets(self, tip: str) -> None:
        """Small: [marquee title | info] — game logo paints on the thumb."""
        pad_h = int(self._spec.pad_h)
        pad_v = int(self._spec.pad_v)
        foot_top = self._img_h
        foot_h = self._footer_h
        info_w = _INFO_PX if not self._info_pix.isNull() else 0
        gap = 4 if info_w else 0
        title_w = max(
            24, self._w - pad_h * 2 - info_w - gap - 3
        )  # outer inset ~1.5/side

        marquee = OverflowMarqueeLabel(self._title, self)
        marquee.setStyleSheet(
            f"QLabel {{ color: #e0e0e0; font-weight: bold; font-size: {int(self._spec.title_font)}px; "
            f"font-family: {tok.FONT_APP}; background: transparent; border: none; }}"
        )
        marquee.setGeometry(
            pad_h + 2,
            foot_top + pad_v,
            title_w,
            max(12, foot_h - pad_v * 2),
        )
        marquee.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._title_marquee = marquee

        if info_w:
            btn = QLabel(self)
            btn.setFixedSize(_INFO_PX, _INFO_PX)
            btn.setPixmap(self._info_pix)
            btn.setToolTip(tip)
            btn.setStyleSheet("QLabel { background: transparent; border: none; }")
            btn.move(
                self._w - pad_h - _INFO_PX - 2,
                foot_top + max(0, (foot_h - _INFO_PX) // 2),
            )
            btn.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            self._info_btn = btn

        dots = TagDotsWidget(parent=self, dot_px=5, gap_px=2, max_dots=3)
        dots.hide()
        self._tag_dots = dots
        self._layout_info_footer_widgets()

    def _layout_info_footer_widgets(self) -> None:
        if self._spec.footer_mode != "info" or self._title_marquee is None:
            return
        pad_h = int(self._spec.pad_h)
        pad_v = int(self._spec.pad_v)
        foot_top = self._img_h
        foot_h = self._footer_h
        info_w = _INFO_PX if not self._info_pix.isNull() else 0
        gap = 4 if info_w else 0
        dots_w = 0
        dots_gap = 0
        if self._tag_dots is not None and self._tags:
            self._tag_dots.set_tags(self._tags)
            dots_w = self._tag_dots.width()
            dots_gap = 3 if dots_w > 0 else 0
            dots_x = self._w - pad_h - info_w - (gap if info_w else 0) - dots_w - 2
            dots_y = foot_top + max(0, (foot_h - self._tag_dots.height()) // 2)
            self._tag_dots.move(dots_x, dots_y)
            self._tag_dots.setVisible(self._info_footer_widgets_visible())
        elif self._tag_dots is not None:
            self._tag_dots.hide()
        title_w = max(
            24, self._w - pad_h * 2 - info_w - gap - dots_w - dots_gap - 3
        )
        self._title_marquee.setGeometry(
            pad_h + 2,
            foot_top + pad_v,
            title_w,
            max(12, foot_h - pad_v * 2),
        )

    def _info_footer_widgets_visible(self) -> bool:
        """Hide child chrome while press-scale paints (children don't transform)."""
        return abs(float(self._scale) - 1.0) < 0.001 and not self._pressed

    def _sync_info_footer_widgets(self) -> None:
        show = self._info_footer_widgets_visible()
        for w in (self._title_marquee, self._info_btn):
            if w is None:
                continue
            if w.isVisible() != show:
                w.setVisible(show)
        if self._tag_dots is not None:
            want_dots = show and bool(self._tags)
            if self._tag_dots.isVisible() != want_dots:
                self._tag_dots.setVisible(want_dots)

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
        if self._spec.footer_mode == "info" or self._tags or self._note:
            self.setToolTip(tip)
        if self._info_btn is not None:
            self._info_btn.setToolTip(tip)

    def note(self) -> str:
        """Stored user note text attached to this screenshot card."""
        return self._note

    def set_note(self, text: str) -> None:
        """Update stored note text, badge visibility, and tooltip."""
        clean = str(text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        if clean == self._note:
            return
        self._note = clean
        if not clean:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=self)
        self._sync_metadata_tooltip()
        self.update()

    def _note_badge_size(self) -> int:
        if self._spec.footer_mode == "info":
            return 16
        if self._spec.footer_mode == "compact":
            return 18
        return 20

    def _note_badge_rect(self) -> QRectF:
        nb = float(self._note_badge_size())
        inset = 6.0
        img_top = 1.5
        img_left = 1.5
        return QRectF(img_left + inset, img_top + float(self._img_h) - nb - inset, nb, nb)

    def tags(self) -> tuple[tuple[str, str], ...]:
        """Assigned ``[(name, hex_color), ...]`` tag badges shown on this card."""
        return self._tags

    def set_tags(self, tags) -> None:
        cleaned = tuple(
            (str(name).strip(), str(color or "#b29ae7").strip())
            for name, color in (tags or ())
            if str(name or "").strip()
        )
        if cleaned == self._tags:
            return
        self._tags = cleaned
        self._sync_metadata_tooltip()
        if self._spec.footer_mode == "info":
            self._layout_info_footer_widgets()
        self.update()

    def set_title(self, title: str) -> None:
        text = (title or "").strip()
        if text == self._title:
            return
        self._title = text
        if self._title_marquee is not None:
            self._title_marquee.setText(text)
        if self._spec.footer_mode == "info":
            tip = self._info_tip or f"{self._title}\n{self._subtitle}".strip()
            self.setToolTip(tip)
            if self._info_btn is not None:
                self._info_btn.setToolTip(tip)
        self.update()

    @staticmethod
    def _normalize_source(source: str) -> str:
        key = (source or "steempeg").strip().lower()
        return "steam" if key == "steam" else "steempeg"

    def source_key(self) -> str:
        return self._source

    def _stop_thumb_fade(self) -> None:
        anim = getattr(self, "_thumb_fade_anim", None)
        if anim is not None:
            anim.stop()
            anim.deleteLater()
            self._thumb_fade_anim = None
        self._thumb_alpha = 1.0

    def _start_thumb_fade(self) -> None:
        self._stop_thumb_fade()
        self._thumb_alpha = 0.0
        anim = QVariantAnimation(self)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setDuration(_THUMB_FADE_MS)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.valueChanged.connect(self._on_thumb_fade_value)
        anim.finished.connect(self._on_thumb_fade_finished)
        self._thumb_fade_anim = anim
        anim.start()
        self.update()

    def _on_thumb_fade_value(self, value) -> None:
        self._thumb_alpha = max(0.0, min(1.0, float(value)))
        self.update()

    def _on_thumb_fade_finished(self) -> None:
        self._thumb_fade_anim = None
        self._thumb_alpha = 1.0
        self.update()

    def _thumb_well_dims(self) -> tuple[int, int, float]:
        img_w = max(1, int(round(self._w - 3.0)))
        img_h = max(1, int(self._img_h))
        dpr_val = round(max(1.0, float(self.devicePixelRatioF() or 1.0)), 2)
        return img_w, img_h, dpr_val

    def _ensure_scaled_thumb(self) -> QPixmap:
        if not self._thumb_path:
            return QPixmap()
        img_w, img_h, dpr_val = self._thumb_well_dims()
        key = (self._thumb_path, img_w, img_h, dpr_val)
        if self._scaled_key == key and not self._scaled_pix.isNull():
            return self._scaled_pix
        cached = _thumb_pixmap_cache.get(key)
        if cached is not None and not cached.isNull():
            _thumb_pixmap_cache.move_to_end(key)
            self._scaled_pix = cached
            self._scaled_key = key
            return cached
        src = self._pix
        if src.isNull() and os.path.isfile(self._thumb_path):
            src = QPixmap(self._thumb_path)
            self._pix = src
        scaled = _build_scaled_thumb_pixmap(src, img_w, img_h, dpr_val)
        if not scaled.isNull():
            _scaled_thumb_cache_put(key, scaled)
            self._scaled_pix = scaled
            self._scaled_key = key
            return scaled
        return QPixmap()

    def set_thumbnail(self, thumb_path: str, *, animate: bool = False) -> None:
        had_thumb = not self._pix.isNull() or not self._scaled_pix.isNull()
        norm_path = str(thumb_path or "")
        if norm_path and norm_path == self._thumb_path and not self._scaled_pix.isNull():
            return
        if norm_path:
            img_w, img_h, dpr_val = self._thumb_well_dims()
            key = (norm_path, img_w, img_h, dpr_val)
            cached = _thumb_pixmap_cache.get(key)
            if cached is not None and not cached.isNull():
                _thumb_pixmap_cache.move_to_end(key)
                self._thumb_path = norm_path
                self._pix = cached
                self._scaled_pix = cached
                self._scaled_key = key
                if animate and not had_thumb and self.isVisible():
                    self._start_thumb_fade()
                else:
                    self._stop_thumb_fade()
                    self.update()
                return
            if os.path.isfile(norm_path):
                pix = QPixmap(norm_path)
                if not pix.isNull():
                    scaled = _build_scaled_thumb_pixmap(pix, img_w, img_h, dpr_val)
                    if not scaled.isNull():
                        _scaled_thumb_cache_put(key, scaled)
                    self._thumb_path = norm_path
                    self._pix = pix
                    self._scaled_pix = scaled
                    self._scaled_key = key
                    if animate and not had_thumb and self.isVisible():
                        self._start_thumb_fade()
                    else:
                        self._stop_thumb_fade()
                        self.update()
                    return
        self._thumb_path = ""
        self._pix = QPixmap()
        self._scaled_pix = QPixmap()
        self._scaled_key = None
        self._stop_thumb_fade()
        self.update()

    def set_game_icon(self, icon_path: str) -> None:
        """Optional ClipCard-style game logo in the footer (local path only)."""
        icon_px = int(self._spec.icon_px)
        norm_path = str(icon_path or "")
        if norm_path and norm_path == self._icon_path and not self._icon.isNull():
            return
        if norm_path and os.path.isfile(norm_path):
            dpr_val = round(max(1.0, float(self.devicePixelRatioF() or 1.0)), 2)
            try:
                from steempeg.ui.icon_shape import get_icon_shape, shaped_game_icon_pixmap

                shape = get_icon_shape()
            except Exception:
                shaped_game_icon_pixmap = None  # type: ignore[assignment]
                shape = "soft"
            cache_key = (norm_path, icon_px, dpr_val, shape)
            cached = _game_icon_cache.get(cache_key)
            if cached is not None and not cached.isNull():
                _game_icon_cache.move_to_end(cache_key)
                self._icon_path = norm_path
                self._icon = cached
                self.update()
                return
            try:
                src = QPixmap(norm_path)
                if not src.isNull() and shaped_game_icon_pixmap is not None:
                    shaped = shaped_game_icon_pixmap(src, icon_px, dpr=dpr_val)
                    if shaped is not None and not shaped.isNull():
                        _game_icon_cache_put(cache_key, shaped)
                        self._icon_path = norm_path
                        self._icon = shaped
                        self.update()
                        return
            except Exception:
                pix = QPixmap(norm_path)
                if not pix.isNull():
                    phys = max(1, int(round(icon_px * dpr_val)))
                    fallback = pix.scaled(
                        phys,
                        phys,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    fallback.setDevicePixelRatio(dpr_val)
                    _game_icon_cache_put(cache_key, fallback)
                    self._icon_path = norm_path
                    self._icon = fallback
                    self.update()
                    return
        self._icon_path = ""
        if not self._icon.isNull():
            self._icon = QPixmap()
            self.update()

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = bool(selected)
        self.update()

    def set_context_target(self, lit: bool) -> None:
        """Highlight the menu target without changing screenshot selection."""
        self._context_lit = bool(lit)
        self.update()

    def set_opened(self, opened: bool) -> None:
        if self._opened == opened:
            return
        self._opened = bool(opened)
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        if self._note:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=self)
        # With grabMouse (paint-drag / press-scale), leaving the tile must not
        # cancel the press — release still arrives on this widget.
        if self._pressed and self.mouseGrabber() is not self:
            self._finish_press(activate=False)
        self.update()
        repaint_widget_margin(self)
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._note:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=self)
        if getattr(self, "_thumb_fade_anim", None) is not None:
            self._stop_thumb_fade()
        if self._pressed:
            self._finish_press(activate=False)
        super().hideEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._note:
            from steempeg.ui.library.note_menu import hide_note_hover_card

            hide_note_hover_card(owner=self)
        if event.button() == Qt.MouseButton.RightButton and self._on_right_click:
            self._on_right_click(event)
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self._begin_press(event.position().toPoint(), event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def begin_external_press(self, global_pos: QPoint, modifiers=Qt.NoModifier) -> None:
        """Continue an LMB press that started on a lazy placeholder (viewport)."""
        self._begin_press(self.mapFromGlobal(global_pos), modifiers)

    def _begin_press(self, local_pos: QPoint, modifiers=Qt.NoModifier) -> None:
        if getattr(self, "_thumb_fade_anim", None) is not None:
            self._stop_thumb_fade()
        self._pressed = True
        self._press_modifiers = modifiers
        self._press_inside = True
        self._dragged = False
        self._press_pos = QPoint(local_pos)
        self._sync_info_footer_widgets()
        self._animate_to(float(CARD_PRESS_SCALE))
        self.grabMouse()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._pressed and self._press_pos is not None:
            inside = self.rect().contains(event.position().toPoint())
            if inside != self._press_inside:
                self._press_inside = inside
                self._animate_to(float(CARD_PRESS_SCALE) if inside else 1.0)
            event.accept()
            return
        if self._note:
            from steempeg.ui.library.note_menu import (
                hide_note_hover_card,
                show_note_hover_card,
            )

            badge_rect = self._note_badge_rect()
            if badge_rect.adjusted(-4.0, -4.0, 4.0, 4.0).contains(event.position()):
                global_tl = self.mapToGlobal(badge_rect.toRect().topLeft())
                anchor = QRect(global_tl, badge_rect.toRect().size())
                show_note_hover_card(self, self._note, anchor_global_rect=anchor)
            else:
                hide_note_hover_card(owner=self)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._pressed:
            inside = self.rect().contains(event.position().toPoint())
            modifiers = self._press_modifiers
            self._finish_press(activate=False)
            if inside:
                if self._on_left_click:
                    click = QMouseEvent(
                        event.type(), event.position(), event.globalPosition(),
                        event.button(), event.buttons(), modifiers,
                    )
                    self._on_left_click(click)
                multi = Qt.ControlModifier | Qt.ShiftModifier | Qt.AltModifier
                if not modifiers & multi and self._on_activate:
                    self._on_activate()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _finish_press(self, *, activate: bool) -> None:
        self._pressed = False
        self._press_pos = None
        if self.mouseGrabber() is self:
            self.releaseMouse()
        self._animate_to(1.0)
        if activate and self._on_activate:
            self._on_activate()

    def _animate_to(self, target: float) -> None:
        if self._anim is not None:
            self._anim.stop()
            self._anim.deleteLater()
            self._anim = None
        start = float(self._scale)
        if abs(start - target) < 0.01:
            self._scale = target
            self._sync_info_footer_widgets()
            self.update()
            repaint_widget_margin(self)
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(start)
        anim.setEndValue(float(target))
        anim.setDuration(int(CARD_PRESS_DURATION_MS))
        anim.setEasingCurve(
            QEasingCurve.Type.OutCubic if target >= start else QEasingCurve.Type.InCubic
        )
        anim.valueChanged.connect(self._on_scale)
        anim.finished.connect(self._on_scale_anim_finished)
        self._anim = anim
        anim.start()

    def _on_scale(self, value) -> None:
        self._scale = float(value)
        self._sync_info_footer_widgets()
        self.update()
        repaint_widget_margin(self)

    def _on_scale_anim_finished(self) -> None:
        self._anim = None
        self._sync_info_footer_widgets()
        self.update()
        repaint_widget_margin(self)

    def sizeHint(self) -> QSize:  # noqa: N802
        return QSize(self._w, self._h)

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        img_bg, footer_bg, idle_border = _photo_chrome()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        p.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

        w, h, img_h = self._w, self._h, self._img_h
        pad_h = int(self._spec.pad_h)
        pad_v = int(self._spec.pad_v)
        icon_px = int(self._spec.icon_px)

        # Whole-card press: scale the entire tile (not only the image well).
        scale = float(self._scale)
        if abs(scale - 1.0) > 0.001:
            cx = w / 2.0
            cy = h / 2.0
            p.translate(cx, cy)
            p.scale(scale, scale)
            p.translate(-cx, -cy)

        # Inset so a 3px ClipCard-style ring never clips.
        outer = QRectF(1.5, 1.5, w - 3.0, h - 3.0)
        card = QPainterPath()
        card.addRoundedRect(outer, _RADIUS, _RADIUS)

        # --- image well (rounded top, square join into footer) ---
        img = QRectF(outer.left(), outer.top(), outer.width(), float(img_h))
        img_path = QPainterPath()
        img_path.addRoundedRect(img, _RADIUS, _RADIUS)
        flat = QPainterPath()
        flat.addRect(QRectF(img.left(), img.bottom() - _RADIUS, img.width(), _RADIUS))
        img_path = img_path.united(flat)

        is_steempeg = self._source != "steam"

        p.save()
        p.setClipPath(img_path.intersected(card))
        p.fillRect(img, img_bg)
        scaled_thumb = self._ensure_scaled_thumb()
        if not scaled_thumb.isNull():
            alpha = max(0.0, min(1.0, float(getattr(self, "_thumb_alpha", 1.0))))
            if alpha < 0.999:
                p.save()
                p.setOpacity(alpha)
                p.drawPixmap(QPointF(img.left(), img.top()), scaled_thumb)
                p.restore()
            else:
                p.drawPixmap(QPointF(img.left(), img.top()), scaled_thumb)
        if is_steempeg:
            p.fillRect(img, accent_qcolor(_STEEMPEG_IMG_WASH))
        # Small: game logo on the thumb (Clips Small language) — frees the strip.
        if self._spec.footer_mode == "info" and not self._icon.isNull():
            inset = 6
            p.drawPixmap(int(img.left()) + inset, int(img.top()) + inset, self._icon)
        if self._note:
            from steempeg.ui.library.note_menu import build_note_badge_pixmap

            nb = self._note_badge_size()
            dpr = max(1.0, float(self.devicePixelRatioF() or 1.0))
            badge_pix = build_note_badge_pixmap(nb, dpr)
            rect = self._note_badge_rect()
            p.drawPixmap(int(round(rect.left())), int(round(rect.top())), badge_pix)
        p.restore()

        # --- ClipCard footer ---
        foot = QRectF(outer.left(), outer.top() + img_h, outer.width(), float(self._footer_h))
        foot_path = QPainterPath()
        foot_path.addRoundedRect(foot, _RADIUS, _RADIUS)
        top_sq = QPainterPath()
        top_sq.addRect(QRectF(foot.left(), foot.top(), foot.width(), _RADIUS))
        foot_path = foot_path.united(top_sq)
        foot_clip = foot_path.intersected(card)
        p.fillPath(foot_clip, footer_bg)
        if is_steempeg:
            p.fillPath(foot_clip, accent_qcolor(_STEEMPEG_FOOTER_WASH))

        from PySide6.QtGui import QFont as _QF

        title_font = tok.ui_qfont(pixel_size=int(self._spec.title_font), weight=_QF.Weight.Bold)
        meta_font = tok.ui_qfont(pixel_size=int(self._spec.meta_font))
        fm_title = QFontMetrics(title_font)
        fm_meta = QFontMetrics(meta_font)

        text_left = int(foot.left()) + pad_h
        text_width = int(foot.width()) - pad_h * 2
        title_top = int(foot.top()) + pad_v
        title_left = text_left
        title_width = text_width

        # Clip footer chrome so oversized logos can't bleed into the meta row.
        p.save()
        p.setClipPath(foot_clip)

        if self._spec.footer_mode == "info":
            # Child marquee + info handle idle; paint fallback while press-scaling.
            if not self._info_footer_widgets_visible():
                info_w = _INFO_PX if not self._info_pix.isNull() else 0
                gap = 4 if info_w else 0
                dots_w = 0
                dots_gap = 0
                if self._tags:
                    shown = min(len(self._tags), 3)
                    dots_w = shown * 5 + max(0, shown - 1) * 2
                    dots_gap = 3
                title_width = max(24, text_width - info_w - gap - dots_w - dots_gap)
                title_rect = QRect(
                    title_left,
                    title_top,
                    title_width,
                    int(foot.height()) - pad_v * 2,
                )
                p.setFont(title_font)
                p.setPen(_TITLE_FG)
                p.drawText(
                    title_rect,
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    fm_title.elidedText(self._title, Qt.TextElideMode.ElideRight, title_width),
                )
                if self._tags:
                    dx = int(foot.right()) - pad_h - info_w - (gap if info_w else 0) - dots_w
                    dy = float(foot.center().y() - 2.5)
                    p.save()
                    p.setPen(Qt.PenStyle.NoPen)
                    for _tname, tcolor in self._tags[:3]:
                        qc = QColor(tcolor)
                        if not qc.isValid():
                            qc = _ACCENT
                        p.setBrush(qc)
                        p.drawEllipse(QRectF(float(dx), dy, 5.0, 5.0))
                        dx += 7
                    p.restore()
                if not self._info_pix.isNull():
                    ix = int(foot.right()) - pad_h - _INFO_PX
                    iy = int(foot.center().y() - _INFO_PX / 2)
                    p.drawPixmap(ix, iy, self._info_pix)
        else:
            title_line_h = fm_title.height()
            if not self._icon.isNull():
                draw_icon_px = min(icon_px, title_line_h)
                icon_y = title_top + max(0, (title_line_h - draw_icon_px) // 2)
                if draw_icon_px == icon_px:
                    p.drawPixmap(text_left, icon_y, self._icon)
                else:
                    p.drawPixmap(
                        QRectF(
                            float(text_left),
                            float(icon_y),
                            float(draw_icon_px),
                            float(draw_icon_px),
                        ),
                        self._icon,
                        QRectF(0.0, 0.0, float(self._icon.width()), float(self._icon.height())),
                    )
                title_left = text_left + draw_icon_px + _ICON_GAP
                title_width = max(24, text_width - draw_icon_px - _ICON_GAP)

            if self._subtitle:
                title_rect = QRect(title_left, title_top, title_width, title_line_h)
                meta_rect = QRect(
                    text_left,
                    title_rect.bottom() + _TITLE_GAP,
                    text_width,
                    fm_meta.height(),
                )
                max_meta_bottom = int(foot.bottom()) - pad_v
                if meta_rect.bottom() > max_meta_bottom:
                    meta_rect.moveBottom(max_meta_bottom)
                p.setFont(title_font)
                p.setPen(_TITLE_FG)
                p.drawText(
                    title_rect,
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    fm_title.elidedText(
                        self._title, Qt.TextElideMode.ElideRight, title_width
                    ),
                )
                source_icon = _load_source_icon(
                    self._source, dpr=max(1.0, float(self.devicePixelRatioF()))
                )
                meta_left = text_left
                meta_text_width = text_width
                if not source_icon.isNull():
                    icon_y = meta_rect.top() + max(
                        0, (meta_rect.height() - _SOURCE_ICON_PX) // 2
                    )
                    p.drawPixmap(text_left, icon_y, source_icon)
                    meta_left = text_left + _SOURCE_ICON_PX + _SOURCE_ICON_GAP
                    meta_text_width = max(
                        24, text_width - _SOURCE_ICON_PX - _SOURCE_ICON_GAP
                    )
                meta_draw = QRect(
                    meta_left,
                    meta_rect.top(),
                    meta_text_width,
                    meta_rect.height(),
                )
                if self._tags:
                    max_tag_w = int(meta_text_width * 0.44)
                    if len(self._tags) == 1 and self._w >= 210:
                        tname, tcolor = self._tags[0]
                        qc = QColor(tcolor)
                        if not qc.isValid():
                            qc = _ACCENT
                        tag_font = tok.ui_qfont(
                            pixel_size=max(9, int(self._spec.meta_font) - 1),
                            weight=_QF.Weight.DemiBold,
                        )
                        tfm = QFontMetrics(tag_font)
                        dot_sz = 6
                        lbl_w = min(
                            max(0, max_tag_w - dot_sz - 4),
                            tfm.horizontalAdvance(tname),
                        )
                        elided_tag = tfm.elidedText(
                            tname, Qt.TextElideMode.ElideRight, lbl_w
                        )
                        total_tag_w = dot_sz + 4 + tfm.horizontalAdvance(elided_tag)
                        tag_x = meta_draw.right() - total_tag_w + 1
                        meta_draw.setWidth(max(24, meta_text_width - total_tag_w - 6))
                        p.save()
                        p.setPen(Qt.PenStyle.NoPen)
                        p.setBrush(qc)
                        p.drawEllipse(
                            QRectF(
                                float(tag_x),
                                meta_rect.top() + (meta_rect.height() - dot_sz) / 2.0,
                                float(dot_sz),
                                float(dot_sz),
                            )
                        )
                        p.setFont(tag_font)
                        p.setPen(qc)
                        p.drawText(
                            QRect(
                                tag_x + dot_sz + 4,
                                meta_rect.top(),
                                tfm.horizontalAdvance(elided_tag) + 2,
                                meta_rect.height(),
                            ),
                            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                            elided_tag,
                        )
                        p.restore()
                    else:
                        dot_sz = 6
                        dot_gap = 3
                        shown = min(len(self._tags), 4)
                        extra = len(self._tags) - shown
                        extra_txt = f"+{extra}" if extra > 0 else ""
                        extra_font = tok.ui_qfont(pixel_size=9, weight=_QF.Weight.Bold)
                        efm = QFontMetrics(extra_font)
                        dots_w = shown * dot_sz + max(0, shown - 1) * dot_gap
                        if extra_txt:
                            dots_w += dot_gap + efm.horizontalAdvance(extra_txt)
                        if dots_w <= max_tag_w + 12:
                            tag_x = meta_draw.right() - dots_w + 1
                            meta_draw.setWidth(max(24, meta_text_width - dots_w - 6))
                            dy = meta_rect.top() + (meta_rect.height() - dot_sz) / 2.0
                            p.save()
                            p.setPen(Qt.PenStyle.NoPen)
                            for _tname, tcolor in self._tags[:shown]:
                                qc = QColor(tcolor)
                                if not qc.isValid():
                                    qc = _ACCENT
                                p.setBrush(qc)
                                p.drawEllipse(
                                    QRectF(float(tag_x), dy, float(dot_sz), float(dot_sz))
                                )
                                tag_x += dot_sz + dot_gap
                            if extra_txt:
                                p.setFont(extra_font)
                                p.setPen(QColor("#b8b8b8"))
                                p.drawText(
                                    QRect(
                                        tag_x,
                                        meta_rect.top(),
                                        efm.horizontalAdvance(extra_txt) + 2,
                                        meta_rect.height(),
                                    ),
                                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                                    extra_txt,
                                )
                            p.restore()
                p.setFont(meta_font)
                p.setPen(accent_qcolor(_STEEMPEG_META_FG) if is_steempeg else _META_FG)
                p.drawText(
                    meta_draw,
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    fm_meta.elidedText(
                        self._subtitle, Qt.TextElideMode.ElideRight, meta_draw.width()
                    ),
                )
            else:
                title_rect = QRect(
                    title_left,
                    title_top,
                    title_width,
                    int(foot.height()) - pad_v * 2,
                )
                p.setFont(title_font)
                p.setPen(_TITLE_FG)
                p.drawText(
                    title_rect,
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
                    fm_title.elidedText(
                        self._title, Qt.TextElideMode.ElideRight, title_width
                    ),
                )

        p.restore()

        # --- ClipCard border overlay ---
        if getattr(self, "_context_lit", False):
            border, width = (QColor("#ffffff") if self._opened or self._selected else accent_qcolor(_ACCENT)), 3.0
        elif self._opened:
            border, width = _ACCENT_OPENED, 2.5
        elif self._selected:
            border, width = accent_qcolor(_ACCENT), 3.0
        elif self._hovered:
            border, width = _ACCENT_HOVER, 2.0
        elif is_steempeg:
            border, width = _STEEMPEG_IDLE_BORDER, 1.5
        else:
            border, width = idle_border, 1.0

        pen = p.pen()
        pen.setColor(border)
        pen.setWidthF(width)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(card)
        p.end()
