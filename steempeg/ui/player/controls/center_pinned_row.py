"""Footer control row with a center widget pinned to the geometric midpoint."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QSizePolicy, QWidget


class CenterPinnedRow(QWidget):
    """Left | right stretch columns with ``center`` overlaid on the true midpoint.

    Side columns may collide under the center when space is tight — the center
    label/timer stays put and stays on top. It is never a layout item, so side
    rails cannot push it aside.
    """

    def __init__(
        self,
        left: QWidget,
        center: QWidget,
        right: QWidget,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.setMinimumHeight(0)
        self._center = center
        self._left = left
        self._right = right
        self._interface_factor = 1.0
        self.on_resized: Callable[[], None] | None = None

        for side in (left, right):
            side.setMinimumWidth(0)
            # Ignored: allocated half-width may be smaller than content; overflow
            # paints under the pinned center instead of shoving it aside.
            side.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.addWidget(left, 1)
        lay.addWidget(right, 1)

        center.setParent(self)
        center.raise_()
        center.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, False)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._reposition_center()
        cb = self.on_resized
        if callable(cb):
            cb()

    def showEvent(self, event):
        super().showEvent(event)
        self._reposition_center()

    def _reposition_center(self) -> None:
        c = self._center
        if c is None:
            return
        c.adjustSize()
        hint = c.sizeHint()
        # Long clips use HH:MM:SS / HH:MM:SS — keep room even if sizeHint lags.
        text_w = 0
        try:
            text = c.text() if hasattr(c, "text") else ""
            if text:
                text_w = c.fontMetrics().horizontalAdvance(text) + round(12 * self._interface_factor)
        except Exception:
            text_w = 0
        # "00:00:00 / 00:00:00" ≈ 155–170px at 13px bold; floor covers 3h+ clips.
        w = max(hint.width(), c.minimumSizeHint().width(), c.minimumWidth(),
                text_w, round(170 * self._interface_factor))
        h = max(hint.height(), c.minimumSizeHint().height(), round(16 * self._interface_factor))
        # True geometric center horizontally — never follows side content.
        x = max(0, (self.width() - w) // 2)
        band = self.height()
        if self._left is not None and self._left.height() > 0:
            band = self._left.height()
        y = max(0, (band - h) // 2)
        c.setGeometry(x, y, w, h)
        c.raise_()

    def refresh_center(self) -> None:
        """Call after the center label text changes (e.g. long duration format)."""
        previous_width = self._center.width()
        self._reposition_center()
        if self._center.width() != previous_width and callable(self.on_resized):
            self.on_resized()

    def right_rail_budget(self) -> int:
        """Space to the right of the actual centered label, including clearance."""
        self._reposition_center()
        right_edge = self._right.geometry().right() + 1
        clearance = round(15 * self._interface_factor)
        return max(0, right_edge - (self._center.geometry().right() + 1) - clearance)

    def has_enlarged_interface(self) -> bool:
        return self._interface_factor > 1.0

    def set_interface_scale(self, scale) -> None:
        self._interface_factor = scale.factor
        self.updateGeometry()
        self.refresh_center()

    def sizeHint(self) -> QSize:
        h = 0
        for w in (self._left, self._right, self._center):
            if w is not None:
                h = max(h, w.sizeHint().height(), w.minimumSizeHint().height())
        return QSize(200, h or 24)

    def minimumSizeHint(self) -> QSize:
        # Do not reserve horizontal space for side rails — they may overlap.
        h = 0
        if self._center is not None:
            h = max(h, self._center.minimumSizeHint().height())
        for w in (self._left, self._right):
            if w is not None:
                h = max(h, w.minimumSizeHint().height())
        return QSize(0, h or 16)
