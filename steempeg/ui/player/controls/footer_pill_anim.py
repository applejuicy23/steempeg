"""Short appear/disappear anims for player-footer pills (Markers gear, Trim tools).

Placement (inline / under theater / under Cancel) stays in ``adaptive_trim_tools`` —
these helpers only fade and, for chips inside a pill, grow/shrink width so the
capsule expands instead of popping.
"""
from __future__ import annotations

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QVariantAnimation,
    Qt,
    SIGNAL,
    Signal,
)
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import QGraphicsEffect, QGraphicsOpacityEffect, QWidget

_DUR_MS = 200


def _stop_group(widget: QWidget, attr: str) -> None:
    group = getattr(widget, attr, None)
    if group is not None:
        # Drop finished handlers before stop so a race cannot hide/show after
        # a newer toggle already owns the widget (spam Trim / Cancel).
        try:
            if group.receivers(SIGNAL("finished()")) > 0:
                group.finished.disconnect()
        except (TypeError, RuntimeError):
            pass
        try:
            group.stop()
        except RuntimeError:
            pass
        setattr(widget, attr, None)
        if attr == "_footer_overlay_anim":
            widget._footer_overlay_anim_show = None  # type: ignore[attr-defined]


def _opacity_effect(widget: QWidget) -> QGraphicsOpacityEffect:
    fx = widget.graphicsEffect()
    if isinstance(fx, QGraphicsOpacityEffect):
        return fx
    fx = QGraphicsOpacityEffect(widget)
    widget.setGraphicsEffect(fx)
    return fx


def _clear_opacity_effect(widget: QWidget) -> None:
    fx = widget.graphicsEffect()
    if isinstance(fx, QGraphicsOpacityEffect):
        widget.setGraphicsEffect(None)


def animate_chip_in_pill(
    chip: QWidget,
    pill: QWidget | None,
    *,
    show: bool,
    target_w: int = 40,
    on_finished=None,
) -> None:
    """Grow/shrink ``chip`` inside ``pill`` (Marker settings gear)."""
    if chip is None:
        return
    _stop_group(chip, "_footer_chip_anim")
    if show == chip.isVisible() and (
        show and chip.width() >= max(8, target_w - 2)
        or (not show and not chip.isVisible())
    ):
        return

    if show:
        chip.setVisible(True)
        chip.setFixedWidth(0)
        fx = _opacity_effect(chip)
        fx.setOpacity(0.0)
        start_w, end_w = 0, max(1, int(target_w))
        start_o, end_o = 0.0, 1.0
    else:
        if not chip.isVisible():
            return
        fx = _opacity_effect(chip)
        fx.setOpacity(1.0)
        start_w, end_w = max(chip.width(), 1), 0
        start_o, end_o = 1.0, 0.0

    group = QParallelAnimationGroup(chip)
    w_anim = QPropertyAnimation(chip, b"maximumWidth", chip)
    w_anim.setDuration(_DUR_MS)
    w_anim.setStartValue(start_w)
    w_anim.setEndValue(end_w)
    w_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    # Keep min in sync so layout actually shrinks the pill.
    w_min = QPropertyAnimation(chip, b"minimumWidth", chip)
    w_min.setDuration(_DUR_MS)
    w_min.setStartValue(start_w)
    w_min.setEndValue(end_w)
    w_min.setEasingCurve(QEasingCurve.Type.OutCubic)
    o_anim = QPropertyAnimation(fx, b"opacity", chip)
    o_anim.setDuration(_DUR_MS)
    o_anim.setStartValue(start_o)
    o_anim.setEndValue(end_o)
    o_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    group.addAnimation(w_anim)
    group.addAnimation(w_min)
    group.addAnimation(o_anim)

    def _finish() -> None:
        chip._footer_chip_anim = None  # type: ignore[attr-defined]
        if show:
            chip.setMinimumWidth(0)
            chip.setMaximumWidth(16777215)
            chip.setFixedWidth(target_w)
            _clear_opacity_effect(chip)
        else:
            chip.hide()
            chip.setMinimumWidth(0)
            chip.setMaximumWidth(16777215)
            chip.setFixedWidth(target_w)
            _clear_opacity_effect(chip)
        if pill is not None:
            pill.updateGeometry()
            pill.adjustSize()
        if on_finished is not None:
            try:
                on_finished()
            except Exception:
                pass

    group.finished.connect(_finish)
    chip._footer_chip_anim = group  # type: ignore[attr-defined]
    group.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)


def animate_geometry_move(widget: QWidget, start: QRect, end: QRect, on_finished=None) -> None:
    """Slide ``widget`` from ``start`` to ``end`` (marker pill teleport)."""
    if widget is None or not start.isValid() or not end.isValid():
        return
    if start == end:
        widget.setGeometry(end)
        if on_finished is not None:
            try:
                on_finished()
            except Exception:
                pass
        return
    _stop_group(widget, "_footer_geom_anim")
    widget.setGeometry(start)
    widget.show()
    widget.raise_()
    anim = QPropertyAnimation(widget, b"geometry", widget)
    anim.setDuration(_DUR_MS)
    anim.setStartValue(start)
    anim.setEndValue(end)
    anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    def _finish() -> None:
        widget._footer_geom_anim = None  # type: ignore[attr-defined]
        widget.setGeometry(end)
        widget.raise_()
        if on_finished is not None:
            try:
                on_finished()
            except Exception:
                pass

    anim.finished.connect(_finish)
    widget._footer_geom_anim = anim  # type: ignore[attr-defined]
    anim.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)


def animate_footer_overlay_widget(
    widget: QWidget,
    *,
    show: bool,
) -> None:
    """Fade the trim tools while adaptive placement owns their geometry."""
    if widget is None:
        return
    prev_fx = widget.graphicsEffect()
    prev_o = float(prev_fx.opacity()) if isinstance(prev_fx, QGraphicsOpacityEffect) else None
    _stop_group(widget, "_footer_overlay_anim")

    if show:
        widget.show()
        widget.raise_()
        fx = _opacity_effect(widget)
        start_o = prev_o if (prev_o is not None and 0.0 < prev_o < 1.0) else 0.0
        fx.setOpacity(start_o)
        end_o = 1.0
    else:
        if not widget.isVisible():
            return
        fx = _opacity_effect(widget)
        start_o = prev_o if (prev_o is not None and prev_o > 0.0) else 1.0
        fx.setOpacity(start_o)
        end_o = 0.0

    group = QParallelAnimationGroup(widget)
    o_anim = QPropertyAnimation(fx, b"opacity", widget)
    o_anim.setDuration(_DUR_MS)
    o_anim.setStartValue(start_o)
    o_anim.setEndValue(end_o)
    o_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
    group.addAnimation(o_anim)

    def _finish() -> None:
        widget._footer_overlay_anim = None  # type: ignore[attr-defined]
        widget._footer_overlay_anim_show = None  # type: ignore[attr-defined]
        if show:
            _clear_opacity_effect(widget)
            widget.raise_()
        else:
            widget.hide()
            _clear_opacity_effect(widget)

    group.finished.connect(_finish)
    widget._footer_overlay_anim = group  # type: ignore[attr-defined]
    widget._footer_overlay_anim_show = bool(show)  # type: ignore[attr-defined]
    group.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)


class _PortalScaleOpacityEffect(QGraphicsEffect):
    """Scale and fade a button around its center for portal press/pop animations."""

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._scale = 1.0
        self._opacity = 1.0

    def set_progress(self, t: float, *, min_scale: float = 0.30) -> None:
        val = float(t)
        self._scale = max(0.05, min_scale + (1.0 - min_scale) * val)
        self._opacity = max(0.0, min(1.0, val))
        self.update()

    def draw(self, painter: QPainter) -> None:
        offset = QPoint()
        pixmap = self.sourcePixmap(
            Qt.CoordinateSystem.LogicalCoordinates,
            offset,
            QGraphicsEffect.PixmapPadMode.NoPad,
        )
        if pixmap.isNull():
            return
        size = pixmap.deviceIndependentSize()
        center = QPointF(offset.x() + size.width() / 2.0, offset.y() + size.height() / 2.0)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.setOpacity(self._opacity)
        painter.translate(center)
        painter.scale(self._scale, self._scale)
        painter.translate(-center)
        painter.drawPixmap(offset, pixmap)
        painter.restore()


class _PortalTransferController(QObject):
    """Two-stage shrink -> swap -> pop animation controller for a single widget."""

    finished = Signal()

    def __init__(
        self,
        widget: QWidget,
        *,
        swap_fn,
        duration_out_ms: int = 105,
        duration_in_ms: int = 135,
        on_finished=None,
    ) -> None:
        super().__init__(widget)
        self._widget = widget
        self._swap_fn = swap_fn
        self._duration_out_ms = max(40, int(duration_out_ms))
        self._duration_in_ms = max(40, int(duration_in_ms))
        self._on_finished = on_finished
        self._stopped = False
        self._active_anim: QVariantAnimation | None = None

    def start(self) -> None:
        widget = self._widget
        widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        fx = _PortalScaleOpacityEffect(widget)
        fx.set_progress(1.0)
        widget.setGraphicsEffect(fx)

        anim = QVariantAnimation(self)
        anim.setDuration(self._duration_out_ms)
        anim.setStartValue(1.0)
        anim.setEndValue(0.0)
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
        anim.valueChanged.connect(lambda v: self._apply_fx_progress(fx, v))
        anim.finished.connect(self._on_out_finished)
        self._active_anim = anim
        anim.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)

    @staticmethod
    def _apply_fx_progress(fx: _PortalScaleOpacityEffect, value) -> None:
        try:
            fx.set_progress(float(value))
        except RuntimeError:
            pass

    def _on_out_finished(self) -> None:
        if self._stopped:
            return
        widget = self._widget
        try:
            widget.setGraphicsEffect(None)
        except RuntimeError:
            return

        if callable(self._swap_fn):
            self._swap_fn()

        if self._stopped:
            return
        fx_in = _PortalScaleOpacityEffect(widget)
        fx_in.set_progress(0.0)
        widget.setGraphicsEffect(fx_in)
        widget.show()
        widget.raise_()

        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(1.25)
        anim = QVariantAnimation(self)
        anim.setDuration(self._duration_in_ms)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(curve)
        anim.valueChanged.connect(lambda v: self._apply_fx_progress(fx_in, v))
        anim.finished.connect(self._on_in_finished)
        self._active_anim = anim
        anim.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)

    def _on_in_finished(self) -> None:
        if self._stopped:
            return
        widget = self._widget
        self._active_anim = None
        if getattr(widget, "_footer_portal_anim", None) is self:
            widget._footer_portal_anim = None  # type: ignore[attr-defined]
        try:
            if isinstance(widget.graphicsEffect(), _PortalScaleOpacityEffect):
                widget.setGraphicsEffect(None)
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            widget.raise_()
        except RuntimeError:
            pass
        self.finished.emit()
        if callable(self._on_finished):
            try:
                self._on_finished()
            except Exception:
                pass

    def stop(self) -> None:
        self._stopped = True
        anim = self._active_anim
        self._active_anim = None
        if anim is not None:
            try:
                anim.finished.disconnect()
            except (TypeError, RuntimeError):
                pass
            try:
                anim.stop()
            except RuntimeError:
                pass


def cancel_portal_anim(widget: QWidget | None) -> None:
    """Stop any running portal animation and restore clean paint/hit-testing."""
    if widget is None:
        return
    _stop_group(widget, "_footer_portal_anim")
    try:
        fx = widget.graphicsEffect()
        if isinstance(fx, (_PortalScaleOpacityEffect, QGraphicsOpacityEffect)):
            widget.setGraphicsEffect(None)
        widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
    except RuntimeError:
        pass


def animate_portal_pop(
    widget: QWidget | None,
    *,
    show: bool,
    duration_ms: int = 130,
    on_finished=None,
) -> None:
    """Press-in or pop-out a single footer button around its center."""
    if widget is None:
        return
    cancel_portal_anim(widget)
    if not show and not widget.isVisible():
        if callable(on_finished):
            on_finished()
        return

    fx = _PortalScaleOpacityEffect(widget)
    fx.set_progress(0.0 if show else 1.0)
    widget.setGraphicsEffect(fx)
    if show:
        widget.show()
        widget.raise_()
    else:
        widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    anim = QVariantAnimation(widget)
    anim.setDuration(max(40, int(duration_ms)))
    anim.setStartValue(0.0 if show else 1.0)
    anim.setEndValue(1.0 if show else 0.0)
    if show:
        curve = QEasingCurve(QEasingCurve.Type.OutBack)
        curve.setOvershoot(1.2)
        anim.setEasingCurve(curve)
    else:
        anim.setEasingCurve(QEasingCurve.Type.InCubic)
    anim.valueChanged.connect(lambda v: _PortalTransferController._apply_fx_progress(fx, v))

    def _finish() -> None:
        if getattr(widget, "_footer_portal_anim", None) is anim:
            widget._footer_portal_anim = None  # type: ignore[attr-defined]
        try:
            if isinstance(widget.graphicsEffect(), _PortalScaleOpacityEffect):
                widget.setGraphicsEffect(None)
            widget.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)
            if not show:
                widget.hide()
            else:
                widget.raise_()
        except RuntimeError:
            pass
        if callable(on_finished):
            try:
                on_finished()
            except Exception:
                pass

    anim.finished.connect(_finish)
    widget._footer_portal_anim = anim  # type: ignore[attr-defined]
    anim.start(QAbstractAnimation.DeletionPolicy.KeepWhenStopped)


def animate_portal_transfer(
    widget: QWidget | None,
    *,
    swap_fn,
    duration_out_ms: int = 105,
    duration_in_ms: int = 135,
    on_finished=None,
) -> None:
    """Press-collapse ``widget``, run ``swap_fn`` at zero, then pop-unpress at target."""
    if widget is None:
        return
    cancel_portal_anim(widget)
    ctrl = _PortalTransferController(
        widget,
        swap_fn=swap_fn,
        duration_out_ms=duration_out_ms,
        duration_in_ms=duration_in_ms,
        on_finished=on_finished,
    )
    widget._footer_portal_anim = ctrl  # type: ignore[attr-defined]
    ctrl.start()
