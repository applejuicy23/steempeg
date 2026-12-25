"""A QLabel that elides its text in the middle and keeps the full text in a tooltip."""
import re

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer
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
        self._inline_sep_icon: QPixmap | None = None
        self._inline_preset_icon: QPixmap | None = None
        self._inline_icon_gap = 5
        self._inline_sep_gap = 6
        self._inline_preset_gap = 4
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
        self._inline_sep_icon = None
        self._inline_preset_icon = None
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
        sep_icon: QPixmap | None = None,
        preset_icon: QPixmap | None = None,
    ) -> None:
        """Render ``prefix`` (optional ``>>`` + preset icon) + inline ``icon`` + ``suffix``."""
        plain = full_text if full_text is not None else f"{prefix}{suffix}"
        self._full_text = plain
        self._inline_prefix = prefix or ""
        self._inline_suffix = suffix or ""
        self._inline_icon = icon if (icon is not None and not icon.isNull()) else None
        self._inline_sep_icon = (
            sep_icon if (sep_icon is not None and not sep_icon.isNull()) else None
        )
        self._inline_preset_icon = (
            preset_icon if (preset_icon is not None and not preset_icon.isNull()) else None
        )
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
        sep_icon = self._inline_sep_icon
        has_icon = icon is not None and not icon.isNull()
        has_sep = sep_icon is not None and not sep_icon.isNull() and "  >>  " in (
            self._inline_prefix if has_icon else self._full_text
        )

        if not has_icon and not has_sep:
            elided = metrics.elidedText(
                self._full_text, Qt.TextElideMode.ElideMiddle, rect.width(),
            )
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, elided)
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        text_color = self._text_color()
        cap_h = max(6.0, float(metrics.capHeight()))
        baseline_y = float(rect.top()) + (
            float(rect.height()) + float(metrics.ascent()) - float(metrics.descent())
        ) / 2.0
        mid_y = baseline_y - cap_h / 2.0
        dot_r = max(1.6, round(cap_h * 0.17, 1))
        dot_d = dot_r * 2.0
        dot_gap = 7.0
        dot_sep = "  •  "

        def _measure_dotted(text: str) -> float:
            if dot_sep not in text:
                return float(metrics.horizontalAdvance(text))
            parts = text.split(dot_sep)
            total = 0.0
            for i, part in enumerate(parts):
                if part:
                    total += float(metrics.horizontalAdvance(part))
                if i < len(parts) - 1:
                    total += dot_gap + dot_d + dot_gap
            return total

        def _draw_dotted(text: str, x_pos: float, max_w: int) -> float:
            if max_w <= 0 or not text:
                return x_pos
            if dot_sep not in text:
                elided = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max_w)
                chunk_rect = rect.adjusted(int(round(x_pos)) - rect.left(), 0, 0, 0)
                if chunk_rect.width() > 0:
                    painter.setPen(text_color)
                    painter.drawText(chunk_rect, Qt.AlignLeft | Qt.AlignVCenter, elided)
                return x_pos + float(metrics.horizontalAdvance(elided))
            if _measure_dotted(text) > float(max_w):
                elided = metrics.elidedText(text, Qt.TextElideMode.ElideRight, max_w)
                chunk_rect = rect.adjusted(int(round(x_pos)) - rect.left(), 0, 0, 0)
                if chunk_rect.width() > 0:
                    painter.setPen(text_color)
                    painter.drawText(chunk_rect, Qt.AlignLeft | Qt.AlignVCenter, elided)
                return x_pos + float(metrics.horizontalAdvance(elided))
            parts = text.split(dot_sep)
            cursor = x_pos
            for i, part in enumerate(parts):
                if part:
                    chunk_rect = rect.adjusted(int(round(cursor)) - rect.left(), 0, 0, 0)
                    painter.setPen(text_color)
                    painter.drawText(chunk_rect, Qt.AlignLeft | Qt.AlignVCenter, part)
                    cursor += float(metrics.horizontalAdvance(part))
                if i < len(parts) - 1:
                    cursor += dot_gap
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(text_color)
                    painter.drawEllipse(QPointF(cursor + dot_r, mid_y), dot_r, dot_r)
                    painter.setBrush(Qt.BrushStyle.NoBrush)
                    cursor += dot_d + dot_gap
            painter.setPen(text_color)
            return cursor

        def _draw_inline_pix(
            pix: QPixmap, x_pos: float, *, center_y: float | None = None
        ) -> float:
            dpr = max(1.0, float(pix.devicePixelRatio()))
            pw = pix.width() / dpr
            ph = pix.height() / dpr
            if center_y is not None:
                py = center_y - ph / 2.0
            else:
                py = float(rect.top()) + (float(rect.height()) - ph) / 2.0
            max_top = float(rect.bottom()) + 1.0 - ph
            if max_top >= float(rect.top()):
                py = max(float(rect.top()), min(py, max_top))
            painter.drawPixmap(QRectF(x_pos, py, pw, ph), pix, QRectF(pix.rect()))
            return pw

        prefix_src = self._inline_prefix if has_icon else self._full_text
        suffix = self._inline_suffix if has_icon else ""
        gap = self._inline_icon_gap
        icon_w = (icon.width() / max(1.0, float(icon.devicePixelRatio()))) if has_icon else 0.0
        suffix_w = _measure_dotted(suffix) if suffix else 0.0
        vendor_tail_w = (
            int(round(icon_w)) + ((gap + int(round(suffix_w))) if suffix else 0)
            if has_icon
            else 0
        )

        cur_x = float(rect.left())
        if has_sep and sep_icon is not None:
            left_part, right_part = prefix_src.split("  >>  ", 1)
            sep_gap = self._inline_sep_gap
            sep_w = sep_icon.width() / max(1.0, float(sep_icon.devicePixelRatio()))
            preset_icon = self._inline_preset_icon
            has_preset = preset_icon is not None and not preset_icon.isNull()
            preset_w = (
                preset_icon.width() / max(1.0, float(preset_icon.devicePixelRatio()))
                if has_preset and preset_icon is not None
                else 0.0
            )
            preset_block = (int(round(preset_w)) + self._inline_preset_gap) if has_preset else 0
            sep_block = sep_gap + int(round(sep_w)) + sep_gap + preset_block
            right_w = int(round(_measure_dotted(right_part)))
            avail_left = max(0, rect.width() - sep_block - right_w - vendor_tail_w)
            elided_left = metrics.elidedText(
                left_part, Qt.TextElideMode.ElideMiddle, avail_left
            )
            painter.setPen(text_color)
            painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, elided_left)
            cur_x += float(metrics.horizontalAdvance(elided_left)) + float(sep_gap)
            _draw_inline_pix(sep_icon, cur_x, center_y=mid_y)
            cur_x += sep_w + float(sep_gap)
            if has_preset and preset_icon is not None:
                _draw_inline_pix(preset_icon, cur_x, center_y=mid_y)
                cur_x += preset_w + float(self._inline_preset_gap)
            avail_right = max(
                0, int(rect.right()) + 1 - int(round(cur_x)) - vendor_tail_w
            )
            cur_x = _draw_dotted(right_part, cur_x, avail_right)
        else:
            avail_prefix = max(0, rect.width() - vendor_tail_w)
            if dot_sep in prefix_src and _measure_dotted(prefix_src) <= float(avail_prefix):
                cur_x = _draw_dotted(prefix_src, cur_x, avail_prefix)
            else:
                elided_prefix = metrics.elidedText(
                    prefix_src, Qt.TextElideMode.ElideMiddle, avail_prefix,
                )
                painter.setPen(text_color)
                painter.drawText(rect, Qt.AlignLeft | Qt.AlignVCenter, elided_prefix)
                cur_x += float(metrics.horizontalAdvance(elided_prefix))

        if has_icon and icon is not None:
            _draw_inline_pix(icon, cur_x, center_y=mid_y)
            if suffix:
                text_x = cur_x + icon_w + float(gap)
                avail_suffix = max(0, int(rect.right()) + 1 - int(round(text_x)))
                _draw_dotted(suffix, text_x, avail_suffix)
