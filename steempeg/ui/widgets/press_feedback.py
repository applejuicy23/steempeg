"""Short press-in feedback for buttons.

Transport buttons scale the icon. Render and player chips scale the live
button paint around its center. Both leave the hitbox and layout unchanged.
"""
from __future__ import annotations

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import QIcon, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QGraphicsEffect,
    QPushButton,
    QStyle,
    QStyleOptionButton,
    QWidget,
)

from steempeg.ui.app_events import install_app_filter
from steempeg.ui.design_tokens import CARD_PRESS_SCALE

_PRESS_DURATION_MS = 95


def repaint_widget_margin(
    widget: QWidget | None,
    *,
    pad: int = 2,
    extra_rect: QRect | None = None,
) -> None:
    """Invalidate an outer margin around *widget* on its enclosing ancestor.

    Clears 1px fractional-DPI antialiasing fringes left on QBackingStore when a
    widget scales down, un-hovers, or shrinks its bounding rect.
    """
    if widget is None:
        return
    try:
        parent = widget.parentWidget()
        if parent is None:
            return
        base = widget.rect()
        if extra_rect is not None and extra_rect.isValid():
            base = base.united(extra_rect)
        padded = base.adjusted(-pad, -pad, pad, pad)
        mapped = QRect(widget.mapToParent(padded.topLeft()), padded.size())
        target = parent
        while (
            target.parentWidget() is not None
            and not target.isWindow()
            and target.objectName() != "qt_scrollarea_viewport"
            and not target.rect().contains(mapped)
        ):
            mapped = QRect(target.mapToParent(mapped.topLeft()), mapped.size())
            target = target.parentWidget()
        target.update(mapped.intersected(target.rect()))
    except RuntimeError:
        pass


def _is_fractional_dpr(widget: QWidget | None) -> bool:
    if widget is None:
        return False
    try:
        dpr = float(widget.devicePixelRatioF() or 1.0)
    except RuntimeError:
        return False
    return abs(dpr - round(dpr)) > 1e-3


class _FractionalDpiFringeGuard(QObject):
    """Repaint outer margins on hover-leave and window-activate at fractional DPI."""

    def eventFilter(self, watched, event):  # noqa: N802
        et = event.type()
        if et in (QEvent.Type.Leave, QEvent.Type.HoverLeave, QEvent.Type.FocusOut):
            if isinstance(watched, QComboBox):
                repaint_widget_margin(watched, pad=3)
            elif (
                et in (QEvent.Type.Leave, QEvent.Type.HoverLeave)
                and isinstance(watched, QAbstractButton)
                and _is_fractional_dpr(watched)
            ):
                repaint_widget_margin(watched, pad=2)
        elif et in (QEvent.Type.WindowActivate, QEvent.Type.WindowDeactivate):
            if isinstance(watched, QWidget) and watched.isWindow() and _is_fractional_dpr(watched):
                try:
                    watched.update()
                except RuntimeError:
                    pass
        return False


def ensure_fractional_dpi_fringe_guard(app=None) -> _FractionalDpiFringeGuard | None:
    """Install the app-wide fractional-DPI margin repaint guard once."""
    qapp = app if app is not None else QApplication.instance()
    if qapp is None:
        return None
    guard = getattr(qapp, "_steempeg_dpi_fringe_guard", None)
    if isinstance(guard, _FractionalDpiFringeGuard):
        return guard
    guard = _FractionalDpiFringeGuard(qapp)
    qapp._steempeg_dpi_fringe_guard = guard  # type: ignore[attr-defined]
    install_app_filter(
        qapp,
        guard,
        QEvent.Type.Leave,
        QEvent.Type.HoverLeave,
        QEvent.Type.FocusOut,
        QEvent.Type.WindowActivate,
        QEvent.Type.WindowDeactivate,
    )
    return guard


def _animate_scale(animation, start: float, target: float, duration_ms: int, apply_scale) -> None:
    animation.stop()
    if abs(start - target) < 0.01:
        apply_scale(target)
        return
    animation.setStartValue(start)
    animation.setEndValue(target)
    animation.setDuration(duration_ms + (25 if target >= start else 0))
    animation.setEasingCurve(QEasingCurve.Type.OutCubic)
    animation.start()


def set_card_pressed(card: QWidget, pressed: bool) -> None:
    """Scale a card's paint while leaving its layout and hitbox at rest."""
    effect = card.graphicsEffect()
    if effect is None and pressed:
        effect = _CardPressEffect(card)
        card.setGraphicsEffect(effect)
    if isinstance(effect, _CardPressEffect):
        effect.animate_to(float(CARD_PRESS_SCALE) if pressed else 1.0)


def reset_card_press(card: QWidget) -> None:
    """Restore full-size paint before capturing a drag preview."""
    effect = card.graphicsEffect()
    if isinstance(effect, _CardPressEffect):
        effect.reset()


class _CardPressEffect(QGraphicsEffect):
    """Apply the chip press transform to a card and all of its children."""

    def __init__(self, card: QWidget):
        super().__init__(card)
        self._scale = 1.0
        self._animation = QVariantAnimation(self)
        self._animation.valueChanged.connect(self._apply_scale)
        self.setEnabled(False)
        card.installEventFilter(self)

    def _apply_scale(self, value: float) -> None:
        self._scale = float(value)
        self.setEnabled(self._scale != 1.0)
        self.update()
        parent = self.parent()
        if isinstance(parent, QWidget):
            repaint_widget_margin(parent)

    def animate_to(self, target: float) -> None:
        _animate_scale(self._animation, self._scale, target, _PRESS_DURATION_MS, self._apply_scale)

    def reset(self) -> None:
        self._animation.stop()
        self._apply_scale(1.0)

    def draw(self, painter: QPainter) -> None:
        offset = QPoint()
        pixmap = self.sourcePixmap(
            Qt.CoordinateSystem.LogicalCoordinates, offset, QGraphicsEffect.PixmapPadMode.NoPad,
        )
        size = pixmap.deviceIndependentSize()
        center = QPointF(offset.x() + size.width() / 2, offset.y() + size.height() / 2)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        painter.translate(center)
        painter.scale(self._scale, self._scale)
        painter.translate(-center)
        painter.drawPixmap(offset, pixmap)
        painter.restore()

    def eventFilter(self, obj, event):  # noqa: N802
        if event.type() == QEvent.Type.Leave:
            self.animate_to(1.0)
        elif event.type() == QEvent.Type.Hide or (
            event.type() == QEvent.Type.EnabledChange and not obj.isEnabled()
        ):
            self.reset()
        return False


def install_press_feedback(
    button: QAbstractButton,
    *,
    pressed_scale: float | None = None,
    duration_ms: int | None = None,
    mode: str = "icon",
) -> PressFeedbackFilter:
    """Attach press feedback; safe to call once per button.

    ``mode``:
      * ``icon`` — scale the painted icon (player transport).
      * ``chip`` — scale the whole button paint.
    """
    if mode == "chip":
        if pressed_scale is None:
            pressed_scale = float(CARD_PRESS_SCALE)
    else:
        if pressed_scale is None:
            pressed_scale = 0.91
    if duration_ms is None:
        duration_ms = _PRESS_DURATION_MS

    existing = getattr(button, "_press_feedback_filter", None)
    if isinstance(existing, PressFeedbackFilter):
        if existing.mode != mode:
            existing.mode = mode
        existing._pressed_scale = float(pressed_scale)
        existing._duration = max(40, int(duration_ms))
        existing.sync_rest()
        return existing
    filt = PressFeedbackFilter(
        button,
        pressed_scale=float(pressed_scale),
        duration_ms=int(duration_ms),
        mode=mode,
    )
    button._press_feedback_filter = filt  # type: ignore[attr-defined]
    return filt


def install_press_feedback_chip(
    button: QAbstractButton | None,
    *,
    pressed_scale: float | None = None,
    duration_ms: int | None = None,
) -> PressFeedbackFilter | None:
    """Scale the whole button in place. No-op for missing or unsupported controls."""
    if not isinstance(button, QPushButton):
        return None
    try:
        button.objectName()
    except RuntimeError:
        return None
    return install_press_feedback(
        button,
        pressed_scale=pressed_scale,
        duration_ms=duration_ms,
        mode="chip",
    )


def install_render_chrome_press_feedback(host: QWidget) -> None:
    """Wire Trim / Start / Leave / Render Settings / Pause / Cancel — not Logs.

    ``host`` is the Steempeg app (or anything that owns these attrs / ``ui``).
    Safe to call repeatedly after density or chrome rebuilds.
    """
    ensure_fractional_dpi_fringe_guard()
    ui = getattr(host, "ui", None)

    install_press_feedback_chip(getattr(host, "btn_trim", None))

    if ui is not None:
        install_press_feedback_chip(getattr(ui, "btn_start", None))
        install_press_feedback_chip(getattr(ui, "btn_pause", None))
        install_press_feedback_chip(getattr(ui, "btn_cancel", None))

    install_press_feedback_chip(getattr(host, "btn_render_settings", None))
    install_press_feedback_chip(getattr(host, "_btn_queue_leave_resume", None))

    strip = getattr(host, "_portable_render_strip", None)
    if strip is not None:
        install_press_feedback_chip(getattr(strip, "btn_start", None))
        install_press_feedback_chip(getattr(strip, "btn_leave", None))
        install_press_feedback_chip(getattr(strip, "btn_pause", None))
        install_press_feedback_chip(getattr(strip, "btn_cancel", None))

    install_press_feedback_chip(getattr(host, "btn_portable_render", None))


class PressFeedbackFilter(QObject):
    def __init__(
        self,
        button: QAbstractButton,
        *,
        pressed_scale: float = 0.88,
        duration_ms: int = 80,
        mode: str = "icon",
    ):
        super().__init__(button)
        self._btn = button
        self._pressed_scale = float(pressed_scale)
        self._duration = max(40, int(duration_ms))
        self.mode = "chip" if mode == "chip" else "icon"
        self._scale = 1.0
        self._anim = QVariantAnimation(self)
        self._anim.valueChanged.connect(lambda value: self._apply_scale(float(value)))
        self._icon_pixmaps = {}
        self._pressed = False
        button.installEventFilter(self)
        button.pressed.connect(self._on_pressed)
        button.released.connect(self._on_released)
        self.sync_rest()

    def sync_rest_icon_size(self) -> None:
        """Back-compat alias used by density / transport paths."""
        self.sync_rest()

    def sync_rest(self) -> None:
        """Refresh the resting paint after density, icon or label changes."""
        self._btn.update()

    def _apply_scale(self, scale: float) -> None:
        self._scale = scale
        self._btn.update()
        repaint_widget_margin(self._btn)

    def _animate_to(self, target: float) -> None:
        _animate_scale(self._anim, self._scale, target, self._duration, self._apply_scale)

    def _on_pressed(self) -> None:
        self._pressed = True
        self._animate_to(self._pressed_scale)

    def _on_released(self) -> None:
        self._pressed = False
        self._animate_to(1.0)

    def _paint_icon(self) -> bool:
        icon = self._btn.icon()
        if icon.isNull():
            return False
        size = self._btn.iconSize()
        dpr = self._btn.devicePixelRatioF()
        mode = QIcon.Mode.Normal if self._btn.isEnabled() else QIcon.Mode.Disabled
        key = (icon.cacheKey(), size.width(), size.height(), dpr, mode)
        if key not in self._icon_pixmaps:
            if len(self._icon_pixmaps) >= 8:
                self._icon_pixmaps.clear()
            self._icon_pixmaps[key] = icon.pixmap(size, dpr, mode)
        pixmap = self._icon_pixmaps[key]
        if pixmap.isNull():
            return False
        logical = pixmap.deviceIndependentSize()
        with QPainter(self._btn) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(self._btn.width() / 2.0, self._btn.height() / 2.0)
            painter.scale(self._scale, self._scale)
            painter.drawPixmap(QPointF(-logical.width() / 2, -logical.height() / 2), pixmap)
        return True

    def _paint_chip(self) -> bool:
        if not isinstance(self._btn, QPushButton) or self._scale == 1.0:
            return False

        option = QStyleOptionButton()
        self._btn.initStyleOption(option)
        center = QPointF(self._btn.width() / 2.0, self._btn.height() / 2.0)
        with QPainter(self._btn) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.translate(center)
            painter.scale(self._scale, self._scale)
            painter.translate(-center)
            draw_button = getattr(self._btn, "draw_press_feedback_chip", None)
            if draw_button is None:
                self._btn.style().drawControl(QStyle.ControlElement.CE_PushButton, option, painter, self._btn)
            else:
                draw_button(painter, option)
        return True

    def eventFilter(self, obj, event):  # noqa: N802
        if obj is not self._btn:
            return False
        et = event.type()
        if et == QEvent.Type.Paint:
            return self._paint_icon() if self.mode == "icon" else self._paint_chip()
        if et in (QEvent.Type.Leave, QEvent.Type.HoverLeave):
            if self._pressed or self._scale < 0.99:
                self._on_released()
            repaint_widget_margin(self._btn)
        elif et in (
            QEvent.Type.Enter,
            QEvent.Type.HoverEnter,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonRelease,
            QEvent.Type.StyleChange,
        ):
            repaint_widget_margin(self._btn)
        elif et in (QEvent.Type.Hide, QEvent.Type.EnabledChange):
            if et == QEvent.Type.Hide or not self._btn.isEnabled():
                self._anim.stop()
                self._pressed = False
                self._apply_scale(1.0)
            repaint_widget_margin(self._btn)
        return False
