"""Shared menu layout for inline asset icons and labels."""

from PySide6.QtCore import QRect, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QIcon, QPen
from PySide6.QtWidgets import QMenu, QStyle, QStyleOption, QStyleOptionMenuItem, QStylePainter


class AssetMenu(QMenu):
    # Match the shared menu's 24 px item padding and 4 px item margin.
    _CONTENT_INSET = 28
    _ICON_SIZE = 16
    _ICON_GAP = 6
    _LABEL_INSET = _CONTENT_INSET + _ICON_SIZE + _ICON_GAP

    def __init__(self, parent=None):
        super().__init__(parent)
        self.aboutToShow.connect(self._reserve_content_width)

    def sizeHint(self) -> QSize:  # noqa: N802
        size = super().sizeHint()
        size.setWidth(max(size.width(), self._content_width()))
        return size

    def _reserve_content_width(self) -> None:
        # Qt sizes its action rectangles separately from the popup's size hint.
        # Reserve the inline icon space even when every action uses a text emoji.
        self.ensurePolished()
        self.setMinimumWidth(self._content_width())

    def _content_width(self) -> int:
        width = 0
        for action in self.actions():
            if action.isSeparator() or not action.isVisible():
                continue
            option = QStyleOptionMenuItem()
            self.initStyleOption(option, action)
            width = max(width, QFontMetrics(option.font).horizontalAdvance(action.text()))
        style = self.style()
        frame = style.pixelMetric(QStyle.PixelMetric.PM_MenuPanelWidth, None, self)
        margin = style.pixelMetric(QStyle.PixelMetric.PM_MenuHMargin, None, self)
        return width + self._LABEL_INSET + self._CONTENT_INSET + 2 * (frame + margin)

    def paintEvent(self, event) -> None:  # noqa: N802
        """Keep Qt's row chrome, but draw assets in the same inset as text emoji."""
        from steempeg.ui import ui_theme as ut

        del event
        painter = QStylePainter(self)
        panel = QStyleOption()
        panel.initFrom(self)
        painter.drawPrimitive(QStyle.PrimitiveElement.PE_PanelMenu, panel)
        colors = ut.menu_popup_colors()
        for action in self.actions():
            if not action.isVisible():
                continue
            option = QStyleOptionMenuItem()
            self.initStyleOption(option, action)
            option.rect = self.actionGeometry(action)
            icon = action.icon()
            option.icon = QIcon()
            option.text = ""
            option.maxIconWidth = 0
            option.menuHasCheckableItems = False
            option.checkType = QStyleOptionMenuItem.CheckType.NotCheckable
            option.checked = False
            painter.save()
            painter.drawControl(QStyle.ControlElement.CE_MenuItem, option)
            painter.restore()
            if action.isSeparator():
                continue
            rect = option.rect
            icon_rect = QRect(rect.left() + self._CONTENT_INSET,
                              rect.center().y() - self._ICON_SIZE // 2,
                              self._ICON_SIZE, self._ICON_SIZE)
            emoji = action.property("inlineEmoji")
            if emoji:
                painter.setFont(option.font)
                painter.drawText(icon_rect, Qt.AlignmentFlag.AlignCenter, emoji)
            else:
                icon.paint(painter, icon_rect, Qt.AlignmentFlag.AlignCenter,
                           QIcon.Mode.Normal if action.isEnabled() else QIcon.Mode.Disabled)
            selected = bool(option.state & QStyle.StateFlag.State_Selected)
            painter.setFont(option.font)
            painter.setPen(QColor(colors.item_selected_fg if selected else colors.fg))
            painter.setOpacity(1.0 if action.isEnabled() else 0.45)
            text_rect = rect.adjusted(self._LABEL_INSET, 0, -self._CONTENT_INSET, 0)
            painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
                             action.text())
            painter.setOpacity(1.0)
            if action.isCheckable() and action.isChecked():
                painter.setPen(QPen(QColor(colors.fg), 1.5))
                x, y = rect.left() + 10, rect.center().y()
                painter.drawLine(x, y, x + 3, y + 3)
                painter.drawLine(x + 3, y + 3, x + 8, y - 3)
