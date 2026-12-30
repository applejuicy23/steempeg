"""Variant C selection jump: scrollbar beacon + floating jump-to-selected button."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF
from PySide6.QtWidgets import (
    QAbstractItemView,
    QListWidget,
    QPushButton,
    QTableWidget,
    QWidget,
)

from steempeg.ui import ui_theme as ut
from steempeg.ui.interface_scale import InterfaceScale
from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.widgets.vertical_scrollbar import SteempegVerticalScrollBar

_BTN_BASE_SIZE = 34
_BTN_MIN_SIZE = 26
_EDGE_MARGIN_X = 8
_EDGE_MARGIN_Y = 8
_OFFSCREEN_PAD = 8
_DPR_CHANGE_EVENT = getattr(QEvent.Type, "DevicePixelRatioChange", None)


class _SelectionJumpButton(QPushButton):
    """Floating circular chevron button shown when the selected item is off-screen."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._direction = "down"
        self._hovered = False
        self.setObjectName("librarySelectionJumpBtn")
        self.setFixedSize(_BTN_BASE_SIZE, _BTN_BASE_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.hide()

    def set_button_size(self, px: int) -> None:
        """Resize the circular jump button safely for runtime UI scaling."""
        size = max(_BTN_MIN_SIZE, int(px))
        if self.width() == size and self.height() == size:
            return
        self.setFixedSize(size, size)
        self.update()

    def direction(self) -> str:
        """Return current chevron direction ('up' or 'down')."""
        return self._direction

    def set_direction(self, direction: str, *, tooltip: str = "") -> None:
        """Set chevron orientation and optional tooltip text."""
        norm = "up" if direction == "up" else "down"
        changed = norm != self._direction
        self._direction = norm
        if tooltip and self.toolTip() != tooltip:
            self.setToolTip(tooltip)
        elif not tooltip and not self.toolTip():
            self.setToolTip("Jump to selected clip")
        if changed:
            self.update()

    def refresh_theme(self) -> None:
        """Repaint button chrome after UI or PRO accent theme changes."""
        self.update()

    def enterEvent(self, event) -> None:  # noqa: N802
        self._hovered = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        self._hovered = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        size = float(min(self.width(), self.height()))
        border_w = max(1.6, size * 0.056)
        inset = max(1.5, border_w * 0.5 + 1.0)
        rect = QRectF(inset, inset, float(self.width()) - inset * 2.0, float(self.height()) - inset * 2.0)
        radius = rect.width() * 0.5

        # Subtle outer shadow ring for legibility over bright thumbnails.
        shadow_rect = rect.adjusted(-0.8, -0.8, 0.8, 0.8)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 110), 1.0))
        painter.drawRoundedRect(shadow_rect, shadow_rect.width() * 0.5, shadow_rect.height() * 0.5)

        palette = ut.active_palette()
        base_fill = QColor(palette.bg_card)
        if not base_fill.isValid():
            base_fill = QColor(28, 25, 34)
        base_fill.setAlpha(240)

        accent = accent_qcolor(QColor("#b29ae7"))
        if self.isDown():
            fill = accent_qcolor(QColor("#2c2240"))
            fill.setAlpha(248)
            border = accent.lighter(120)
        elif self._hovered:
            fill = accent_qcolor(QColor("#3a2e54"))
            fill.setAlpha(248)
            border = accent.lighter(115)
        else:
            fill = base_fill
            border = accent

        painter.setBrush(fill)
        painter.setPen(QPen(border, border_w))
        painter.drawRoundedRect(rect, radius, radius)

        cx = self.width() * 0.5
        cy = self.height() * 0.5
        half_w = size * 0.185
        half_h = size * 0.105
        if self._direction == "up":
            opt_cy = cy - 0.5
            pts = [
                QPointF(cx - half_w, opt_cy + half_h),
                QPointF(cx, opt_cy - half_h),
                QPointF(cx + half_w, opt_cy + half_h),
            ]
        else:
            opt_cy = cy + 0.5
            pts = [
                QPointF(cx - half_w, opt_cy - half_h),
                QPointF(cx, opt_cy + half_h),
                QPointF(cx + half_w, opt_cy - half_h),
            ]
        icon_color = QColor("#ffffff" if self._hovered else "#f0eaff")
        stroke_w = max(2.1, size * 0.072)
        pen = QPen(
            icon_color,
            stroke_w,
            Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap,
            Qt.PenJoinStyle.RoundJoin,
        )
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawPolyline(QPolygonF(pts))
        painter.end()


class LibrarySelectionJumpController(QObject):
    """Keeps a scrollbar beacon and floating jump button synced with library selection."""

    def __init__(
        self,
        view: QAbstractItemView,
        *,
        item_label: str = "clip",
        on_jump_materialize: Callable[[object], None] | None = None,
        is_busy_fn: Callable[[], bool] | None = None,
    ) -> None:
        super().__init__(view)
        self._view = view
        self._item_label = item_label
        self._on_jump_materialize = on_jump_materialize
        self._is_busy_fn = is_busy_fn
        self._scale = InterfaceScale()
        self._button = _SelectionJumpButton(view)
        self._button.clicked.connect(self.jump_to_selected)

        self._sync_timer = QTimer(self)
        self._sync_timer.setSingleShot(True)
        self._sync_timer.setInterval(0)
        self._sync_timer.timeout.connect(self.sync)

        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(60)
        self._settle_timer.timeout.connect(self.sync)

        bar = view.verticalScrollBar()
        if bar is not None:
            bar.valueChanged.connect(self.sync)
            bar.rangeChanged.connect(self.schedule_sync)
            if isinstance(bar, SteempegVerticalScrollBar):
                bar.beacon_clicked.connect(self.jump_to_selected)

        if hasattr(view, "itemSelectionChanged"):
            view.itemSelectionChanged.connect(self.schedule_sync)

        model = view.model()
        if model is not None:
            for sig_name in ("rowsInserted", "rowsRemoved", "modelReset", "layoutChanged"):
                sig = getattr(model, sig_name, None)
                if sig is not None:
                    sig.connect(self.schedule_sync)

        view.installEventFilter(self)
        vp = view.viewport()
        if vp is not None:
            vp.installEventFilter(self)

    def button(self) -> _SelectionJumpButton:
        """Expose the floating jump button (used by layout/tests)."""
        return self._button

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        try:
            view = self._view
            vp = view.viewport()
            kind = event.type()
            if obj is view:
                if kind in (QEvent.Type.Show, QEvent.Type.Hide):
                    self.schedule_sync()
                elif kind == QEvent.Type.Resize:
                    self.schedule_sync()
                    self._settle_timer.start(60)
                elif _DPR_CHANGE_EVENT is not None and kind == _DPR_CHANGE_EVENT:
                    self._button.update()
                    self.schedule_sync()
                    self._settle_timer.start(60)
            elif obj is vp and kind == QEvent.Type.Resize:
                self.schedule_sync()
                self._settle_timer.start(60)
        except (AttributeError, RuntimeError):
            return False
        return False

    def apply_scale(self, scale: InterfaceScale | None = None) -> None:
        """Apply runtime UI / QT Live scale to the floating button and reposition it."""
        if scale is not None:
            self._scale = scale
        try:
            self._button.set_button_size(max(_BTN_MIN_SIZE, self._scale.pixels(_BTN_BASE_SIZE)))
            bar = self._view.verticalScrollBar()
            if bar is not None:
                bar.update()
        except RuntimeError:
            return
        self.sync()
        self._settle_timer.start(60)

    def _visible_grid_content_right(self, view: QListWidget) -> int:
        """Return the rightmost painted card edge among currently visible grid items."""
        vp = view.viewport()
        vp_rect = vp.rect()
        if vp_rect.isEmpty():
            return 0
        vp_offset_x = vp.mapTo(view, QPoint(0, 0)).x()
        count = view.count()
        # Probe interior points so grid spacing margins don't return an invalid index.
        start = 0
        for probe in (
            QPoint(24, 24),
            QPoint(max(1, vp_rect.width() // 2), 24),
            QPoint(24, min(max(1, vp_rect.height() - 1), 72)),
        ):
            idx = view.indexAt(probe)
            if idx.isValid():
                start = max(0, idx.row() - 6)
                break
        right_edge = 0
        seen = 0
        for i in range(start, count):
            it = view.item(i)
            if it is None or it.isHidden():
                continue
            r = view.visualItemRect(it)
            if not r.isValid():
                continue
            if r.top() > vp_rect.bottom():
                break
            if r.bottom() < vp_rect.top():
                continue
            card = view.itemWidget(it)
            if card is not None and card.width() > 0:
                edge = vp_offset_x + card.geometry().left() + card.width()
            else:
                hint_w = it.sizeHint().width()
                item_w = min(r.width(), hint_w) if hint_w > 0 else r.width()
                edge = vp_offset_x + r.left() + item_w
            if edge > right_edge:
                right_edge = edge
            seen += 1
            if seen >= 24:
                break
        return right_edge

    def schedule_sync(self, *_args) -> None:
        """Coalesce burst filter/sort/scan updates into one sync pass."""
        try:
            if not self._sync_timer.isActive():
                self._sync_timer.start(0)
        except RuntimeError:
            pass

    def _is_busy(self) -> bool:
        if callable(self._is_busy_fn):
            try:
                return bool(self._is_busy_fn())
            except Exception:
                return False
        return False

    def _list_selected_item(self, view: QListWidget):
        cur = view.currentItem()
        if cur is not None and cur.isSelected() and not cur.isHidden():
            return cur
        for item in view.selectedItems():
            if item is not None and not item.isHidden():
                return item
        return None

    def _table_selected_row(self, view: QTableWidget) -> int:
        cur = view.currentRow()
        sm = view.selectionModel()
        if cur >= 0 and not view.isRowHidden(cur):
            if sm is not None and sm.isRowSelected(cur, view.rootIndex()):
                return cur
        if sm is not None:
            for idx in sm.selectedRows():
                row = idx.row()
                if 0 <= row < view.rowCount() and not view.isRowHidden(row):
                    return row
        return -1

    def _selected_visible_target(self) -> tuple[object | None, float | None, str | None]:
        """Return ``(target_item, beacon_ratio, offscreen_direction)`` for the view."""
        view = self._view
        try:
            bar = view.verticalScrollBar()
            if (
                bar is None
                or self._is_busy()
                or not view.isVisible()
                or bar.maximum() <= bar.minimum()
            ):
                return None, None, None
        except RuntimeError:
            return None, None, None

        if isinstance(view, QListWidget):
            target = self._list_selected_item(view)
            if target is None:
                return None, None, None
            count = view.count()
            first_vis = None
            for i in range(count):
                it = view.item(i)
                if it is not None and not it.isHidden():
                    first_vis = it
                    break
            last_vis = None
            for i in range(count - 1, -1, -1):
                it = view.item(i)
                if it is not None and not it.isHidden():
                    last_vis = it
                    break
            if first_vis is None or last_vis is None:
                return None, None, None

            target_r = view.visualItemRect(target)
            first_r = view.visualItemRect(first_vis)
            last_r = view.visualItemRect(last_vis)
            if not target_r.isValid() or target_r.height() <= 0:
                return None, None, None

            vp_rect = view.viewport().rect()
            if target_r.bottom() < vp_rect.top() + _OFFSCREEN_PAD:
                direction: str | None = "up"
            elif target_r.top() > vp_rect.bottom() - _OFFSCREEN_PAD:
                direction = "down"
            else:
                direction = None

            scroll_y = int(view.verticalOffset())
            top_y = scroll_y + first_r.top()
            bottom_y = scroll_y + last_r.bottom()
            center_y = scroll_y + target_r.center().y()
            span = max(1.0, float(bottom_y - top_y))
            ratio = max(0.0, min(1.0, (center_y - top_y) / span))
            return target, ratio, direction

        if isinstance(view, QTableWidget):
            target_row = self._table_selected_row(view)
            if target_row < 0:
                return None, None, None
            row_count = view.rowCount()
            first_vis_row = -1
            for r in range(row_count):
                if not view.isRowHidden(r):
                    first_vis_row = r
                    break
            last_vis_row = -1
            for r in range(row_count - 1, -1, -1):
                if not view.isRowHidden(r):
                    last_vis_row = r
                    break
            if first_vis_row < 0 or last_vis_row < 0:
                return None, None, None

            row_top = view.rowViewportPosition(target_row)
            row_h = max(1, view.rowHeight(target_row))
            vp_h = max(1, view.viewport().height())
            if row_top + row_h < _OFFSCREEN_PAD:
                direction = "up"
            elif row_top > vp_h - _OFFSCREEN_PAD:
                direction = "down"
            else:
                direction = None

            first_top = view.rowViewportPosition(first_vis_row)
            last_bottom = view.rowViewportPosition(last_vis_row) + max(
                1, view.rowHeight(last_vis_row)
            )
            center_y = row_top + row_h * 0.5
            span = max(1.0, float(last_bottom - first_top))
            ratio = max(0.0, min(1.0, (center_y - first_top) / span))
            return view.item(target_row, 0), ratio, direction

        return None, None, None

    def _current_target_any_scroll(self):
        """Return the currently selected visible item even when scroll range is 0."""
        view = self._view
        if isinstance(view, QListWidget):
            return self._list_selected_item(view)
        if isinstance(view, QTableWidget):
            row = self._table_selected_row(view)
            return view.item(row, 0) if row >= 0 else None
        return None

    def sync(self, *_args) -> None:
        """Update the scrollbar beacon ratio and floating button visibility/position."""
        try:
            view = self._view
            bar = view.verticalScrollBar()
        except RuntimeError:
            return
        _target, ratio, direction = self._selected_visible_target()
        if isinstance(bar, SteempegVerticalScrollBar):
            bar.set_selection_beacon(ratio)

        btn = self._button
        if direction in ("up", "down"):
            place = "above" if direction == "up" else "below"
            btn.set_direction(
                direction,
                tooltip=f"Jump to selected {self._item_label} ({place})",
            )
            if isinstance(bar, SteempegVerticalScrollBar) and bar.isVisible():
                bar_origin = bar.mapTo(view, QPoint(0, 0))
                groove = bar._groove_rect()
                track_left = bar_origin.x() + groove.left()
                groove_top = bar_origin.y() + groove.top()
                groove_bottom = bar_origin.y() + groove.bottom() + 1
            elif bar is not None and bar.isVisible():
                bar_origin = bar.mapTo(view, QPoint(0, 0))
                track_left = bar_origin.x() + 2
                groove_top = bar_origin.y() + 4
                groove_bottom = bar_origin.y() + bar.height() - 4
            else:
                track_left = view.width()
                groove_top = 4
                groove_bottom = view.height() - 4

            gap = max(8, round(btn.width() * 0.28))
            x = max(6, track_left - btn.width() - gap)
            if isinstance(view, QListWidget):
                content_right = self._visible_grid_content_right(view)
                gutter = track_left - content_right
                max_center_gutter = round(btn.width() * 2.1)
                if content_right > 0 and btn.width() - 4 <= gutter <= max_center_gutter:
                    x = round((content_right + track_left - btn.width()) / 2.0)
                    x = min(x, track_left - btn.width() - 2)
                    x = max(4, x)

            top_inset = 0
            if isinstance(view, QTableWidget) and view.horizontalHeader().isVisible():
                top_inset = view.horizontalHeader().height()
            if direction == "up":
                y = max(top_inset + 6, groove_top + 2)
            else:
                y = max(
                    top_inset + 6,
                    min(view.height() - btn.height() - 6, groove_bottom - btn.height() - 2),
                )
            btn.move(x, y)
            btn.show()
            btn.raise_()
        else:
            btn.hide()

    def jump_to_selected(self) -> bool:
        """Scroll the selected non-hidden item to center, materialize, and pulse it."""
        target, _ratio, _direction = self._selected_visible_target()
        if target is None:
            target = self._current_target_any_scroll()
        if target is None:
            return False

        view = self._view
        view.scrollToItem(target, QAbstractItemView.ScrollHint.PositionAtCenter)
        if callable(self._on_jump_materialize):
            try:
                self._on_jump_materialize(target)
            except Exception:
                pass
        if isinstance(view, QListWidget):
            card = view.itemWidget(target)
            if card is not None and hasattr(card, "pulse_locate_highlight"):
                try:
                    card.pulse_locate_highlight()
                except RuntimeError:
                    pass
        self.sync()
        self.schedule_sync()
        return True

    def refresh_theme(self) -> None:
        """Re-paint both the floating jump button and scrollbar beacon."""
        try:
            self._button.refresh_theme()
            bar = self._view.verticalScrollBar()
            if bar is not None:
                bar.update()
        except RuntimeError:
            pass


def install_selection_jump_controller(
    view: QAbstractItemView | None,
    *,
    item_label: str = "clip",
    on_jump_materialize: Callable[[object], None] | None = None,
    is_busy_fn: Callable[[], bool] | None = None,
) -> LibrarySelectionJumpController | None:
    """Install (idempotently) a selection jump controller on a library view."""
    if view is None:
        return None
    existing = getattr(view, "_selection_jump_ctl", None)
    if isinstance(existing, LibrarySelectionJumpController):
        return existing
    ctl = LibrarySelectionJumpController(
        view,
        item_label=item_label,
        on_jump_materialize=on_jump_materialize,
        is_busy_fn=is_busy_fn,
    )
    view._selection_jump_ctl = ctl  # type: ignore[attr-defined]
    return ctl
