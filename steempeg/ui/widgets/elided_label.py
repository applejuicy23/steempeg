"""A QLabel that elides its text in the middle and keeps the full text in a tooltip."""
import re

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPalette, QPixmap
from PySide6.QtWidgets import QLabel, QStyleOptionFrame

_COLOR_RE = re.compile(r"color:\s*([^;}\s]+)", re.IGNORECASE)


class ElidedLabel(QLabel):
    """Shows '...' in the middle of text that is too wide, with the full text on hover."""

    _MAX_LAYOUT_RETRIES = 8

    def __init__(self, text="", parent=None):
        super().__init__(parent)
        self._full_text = ""
        self._inline_prefix = ""
        self._inline_suffix = ""
        self._inline_icon: QPixmap | None = None
        self._inline_icon_gap = 5
        self._layout_retry_pending = False
        self._layout_retries = 0
        if text:
            self.setText(text)

    def setStyleSheet(self, stylesheet):
        super().setStyleSheet(stylesheet)
        style = self.style()
        style.unpolish(self)
        style.polish(self)
        self.update()

    def setText(self, text):
        self._full_text = text
        self._inline_prefix = ""
        self._inline_suffix = ""
        self._inline_icon = None
        super().setText(text)  # let Qt compute the preferred size
        self.setToolTip(text)  # hover over the cut text to see the full path
        self._layout_retries = 0
        self.update()

    def set_rich_summary(
        self,
        prefix: str,
        icon: QPixmap | None,
        suffix: str,
        *,
        full_text: str | None = None,
    ) -> None:
        """Render ``prefix`` + inline ``icon`` + ``suffix``, eliding ``prefix`` if tight."""
        plain = full_text if full_text is not None else f"{prefix}{suffix}"
        self._full_text = plain
        self._inline_prefix = prefix or ""
        self._inline_suffix = suffix or ""
        self._inline_icon = icon if (icon is not None and not icon.isNull()) else None
        super().setText(plain)
        self.setToolTip(plain)
        self._layout_retries = 0
        self.update()

    def showEvent(self, event):
        super().showEvent(event)
        self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if event.size().width() > 1:
            self._layout_retries = 0
        self.update()

    def sizeHint(self):
        sh = super().sizeHint()
        return QSize(0, sh.height())

    def minimumSizeHint(self):
        sh = super().minimumSizeHint()
        return QSize(0, sh.height())

    def _schedule_layout_repaint(self) -> None:
        if self._layout_retry_pending:
            return
        if self._layout_retries >= self._MAX_LAYOUT_RETRIES:
            return
        self._layout_retry_pending = True
        QTimer.singleShot(0, self._repaint_after_layout)

    def _repaint_after_layout(self) -> None:
        self._layout_retry_pending = False
        self._layout_retries += 1
        self.update()

    def _text_color(self) -> QColor:
        match = _COLOR_RE.search(self.styleSheet() or "")
        if match is not None:
            color = QColor(match.group(1).strip())
            if color.isValid():
                return color

        opt = QStyleOptionFrame()
        self.initStyleOption(opt)
        color = opt.palette.color(QPalette.ColorRole.Text)
        if color.isValid():
            return color
        return self.palette().color(QPalette.ColorRole.WindowText)

    def paintEvent(self, event):
        rect = self.contentsRect()
        if rect.width() <= 1:
            if self._full_text:
                self._schedule_layout_repaint()
            return

        painter = QPainter(self)
        painter.setFont(self.font())
        painter.setPen(self._text_color())
        metrics = self.fontMetrics()

        icon = self._inline_icon
        if icon is None or icon.isNull():
            elided = metrics.elidedText(
                self._full_text, Qt.TextElideMode.ElideMiddle, rect.width(),
            )
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, elided)
            return

        dpr = max(1.0, float(icon.devicePixelRatio()))
        icon_w = icon.width() / dpr
        icon_h = icon.height() / dpr
        suffix = self._inline_suffix
        suffix_w = metrics.horizontalAdvance(suffix) if suffix else 0
        gap = self._inline_icon_gap
        tail_w = int(round(icon_w)) + ((gap + suffix_w) if suffix else 0)
        avail_prefix = max(0, rect.width() - tail_w)
        elided_prefix = metrics.elidedText(
            self._inline_prefix, Qt.TextElideMode.ElideMiddle, avail_prefix,
        )
        painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, elided_prefix)

        x = float(rect.left() + metrics.horizontalAdvance(elided_prefix))
        icon_y = float(rect.top()) + (float(rect.height()) - icon_h) / 2.0
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        painter.drawPixmap(QRectF(x, icon_y, icon_w, icon_h), icon, QRectF(icon.rect()))
        if suffix:
            text_x = int(round(x + icon_w + gap))
            suffix_rect = rect.adjusted(text_x - rect.left(), 0, 0, 0)
            if suffix_rect.width() > 0:
                painter.drawText(suffix_rect, Qt.AlignLeft | Qt.AlignVCenter, suffix)
