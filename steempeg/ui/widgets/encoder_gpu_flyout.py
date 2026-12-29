"""Passive right-hand GPU/CPU tile flyout for Hardware Encoder combo boxes."""
from __future__ import annotations

import sys
from typing import Callable, Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QCursor,
    QGuiApplication,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.hw_devices import HardwareEncoderDevice
from steempeg.ui import design_tokens as tok
from steempeg.ui.pro_appearance import accent_color
from steempeg.ui.widgets.combo_chrome import _combo_colors
from steempeg.ui.widgets.splash_layout import fit_splash_layout


def build_lock_icon(size_px: int = 13, color: str = "#8f8f9c") -> QIcon:
    """Crisp vector padlock icon for locked CPU rows."""
    size = max(10, int(size_px))
    dpr = 2.0
    phys = max(1, int(round(size * dpr)))
    pix = QPixmap(phys, phys)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stroke = max(1.15, size * 0.105)
    pen = QPen(QColor(color), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    s = float(size) / 14.0
    p.drawArc(QRectF(4.2 * s, 1.8 * s, 5.6 * s, 5.4 * s), 0, 180 * 16)
    p.drawLine(QPointF(4.2 * s, 4.5 * s), QPointF(4.2 * s, 6.2 * s))
    p.drawLine(QPointF(9.8 * s, 4.5 * s), QPointF(9.8 * s, 6.2 * s))
    p.drawRoundedRect(QRectF(2.7 * s, 6.1 * s, 8.6 * s, 6.1 * s), 1.6 * s, 1.6 * s)
    p.end()
    return QIcon(pix)


def build_check_icon(size_px: int = 12, color: str = "#b29ae7") -> QIcon:
    """Crisp vector checkmark icon indicating the selected GPU device."""
    size = max(10, int(size_px))
    dpr = 2.0
    phys = max(1, int(round(size * dpr)))
    pix = QPixmap(phys, phys)
    pix.setDevicePixelRatio(dpr)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    stroke = max(1.4, size * 0.15)
    pen = QPen(QColor(accent_color(color)), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)

    s = float(size) / 12.0
    path = QPainterPath()
    path.moveTo(2.1 * s, 6.3 * s)
    path.lineTo(4.9 * s, 9.1 * s)
    path.lineTo(10.0 * s, 3.1 * s)
    p.drawPath(path)
    p.end()
    return QIcon(pix)


class _DeviceRowButton(QPushButton):
    """Single combo-style tile inside ``EncoderDeviceFlyout``."""

    def __init__(
        self,
        device: HardwareEncoderDevice,
        *,
        selected: bool,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.device = device
        self._selected = bool(selected)
        self._hovered = False
        self.setObjectName("EncoderGpuRow")
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setMinimumHeight(30)
        self.setSizePolicy(
            self.sizePolicy().horizontalPolicy().MinimumExpanding,
            self.sizePolicy().verticalPolicy().Fixed,
        )

        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 4, 12, 4)
        lay.setSpacing(8)

        self._icon_lbl = QLabel(self)
        self._icon_lbl.setFixedSize(14, 14)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setStyleSheet("background: transparent; border: none;")
        self._icon_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._name_lbl = QLabel(device.name, self)
        self._name_lbl.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        lay.addWidget(self._icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self._name_lbl, 1, Qt.AlignmentFlag.AlignVCenter)

        if device.locked:
            self.setEnabled(False)
            self.setCursor(Qt.CursorShape.ArrowCursor)
            self.setToolTip("Software encoding uses the system CPU")
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

        self._apply_tile_style()
        self.setMinimumWidth(self._icon_lbl.width() + self._name_lbl.sizeHint().width() + 34)

    def set_hovered(self, hovered: bool) -> None:
        if self.device.locked:
            return
        flag = bool(hovered)
        if flag == self._hovered:
            return
        self._hovered = flag
        self._apply_tile_style()

    def _apply_tile_style(self) -> None:
        c = _combo_colors()
        sel_border = accent_color("#b29ae7")
        hover_border = accent_color("#6b5a8e")

        if self.device.locked:
            self._icon_lbl.setPixmap(build_lock_icon(13, c.popup_dis_fg).pixmap(13, 13))
            fg = c.popup_dis_fg
            bg = c.popup_dis_bg
            border = c.popup_border
        elif self._selected:
            self._icon_lbl.setPixmap(build_check_icon(12, "#b29ae7").pixmap(12, 12))
            fg = c.popup_sel_fg
            bg = c.popup_item_hover if self._hovered else c.popup_sel_bg
            border = sel_border
        elif self._hovered:
            self._icon_lbl.clear()
            fg = c.popup_sel_fg
            bg = c.popup_item_hover
            border = hover_border
        else:
            self._icon_lbl.clear()
            fg = tok.TEXT_TITLE
            bg = c.popup_item_bg
            border = "transparent"

        self._name_lbl.setStyleSheet(
            f"color: {fg}; font-family: {tok.FONT_APP}; font-size: 12px; font-weight: bold; "
            f"background: transparent; border: none;"
        )
        self.setStyleSheet(
            f"QPushButton#EncoderGpuRow {{"
            f" background-color: {bg};"
            f" border: 2px solid {border};"
            f" border-radius: 6px;"
            f" text-align: left;"
            f"}}"
        )


class EncoderDeviceFlyout(QFrame):
    """Passive frameless floating tile list beside the open Hardware Encoder dropdown."""

    device_selected = Signal(str, str, object)  # (codec, display_name, HardwareEncoderDevice)
    _RADIUS = 10.0

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus,
        )
        self.setObjectName("EncoderDeviceFlyout")
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setAutoFillBackground(False)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        self._bg = "#1a1a1a"
        self._border = "#333333"
        self._codec = ""
        self._display_name = ""
        self._shown_key: tuple | None = None
        self._rows: list[_DeviceRowButton] = []

        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(5, 5, 5, 5)
        self._layout.setSpacing(3)
        self._refresh_chrome_colors()

    def _refresh_chrome_colors(self) -> None:
        c = _combo_colors()
        self._bg = c.popup_bg
        self._border = c.popup_border

    def _shape(self, inset: float = 1.0) -> QPainterPath:
        path = QPainterPath()
        rect = QRectF(self.rect()).adjusted(inset, inset, -inset, -inset)
        path.addRoundedRect(rect, self._RADIUS, self._RADIUS)
        return path

    def _apply_mask(self) -> None:
        poly = self._shape(inset=0.0).toFillPolygon().toPolygon()
        if poly.isEmpty():
            self.clearMask()
        else:
            self.setMask(QRegion(poly))
        if sys.platform != "win32":
            return
        try:
            import ctypes

            hwnd = int(self.winId())
            if not hwnd:
                return
            pref = ctypes.c_int(1)  # DWMWCP_DONOTROUND
            ctypes.windll.dwmapi.DwmSetWindowAttribute(
                hwnd, 33, ctypes.byref(pref), ctypes.sizeof(pref)
            )
        except Exception:
            return

    def show_passive(self) -> None:
        """Show without activating so the combo popup keeps focus."""
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        if sys.platform == "win32":
            try:
                import ctypes

                self.createWinId()
                hwnd = int(self.winId())
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                    if not self.isVisible():
                        self.setVisible(True)
                    return
            except Exception:
                pass
        self.show()

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        path = self._shape(inset=1.0)
        painter.fillPath(path, QColor(self._bg))
        painter.setPen(QPen(QColor(self._border), 2.0))
        painter.drawPath(path)

    def showEvent(self, event) -> None:  # noqa: N802
        self._apply_mask()
        super().showEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802
        self._apply_mask()
        super().resizeEvent(event)

    def set_devices(
        self,
        *,
        codec: str,
        display_name: str,
        devices: list[HardwareEncoderDevice],
        selected_id: str | None,
    ) -> bool:
        """Populate tiles unless already showing the exact same state. Returns True if rebuilt."""
        self._refresh_chrome_colors()
        codec_s = str(codec or "")
        disp_s = str(display_name or "")
        active_id = str(selected_id or "").strip()
        if not active_id and devices and not devices[0].locked:
            active_id = devices[0].device_id
        key = (
            codec_s,
            disp_s,
            active_id,
            tuple((d.device_id, d.name, bool(d.locked)) for d in devices),
        )
        if self._shown_key == key and self._rows:
            for row in self._rows:
                row.show()
            return False

        self._shown_key = key
        self._codec = codec_s
        self._display_name = disp_s

        while self._layout.count():
            item = self._layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self._rows = []

        for dev in devices:
            is_sel = (not dev.locked) and (dev.device_id == active_id)
            btn = _DeviceRowButton(dev, selected=is_sel, parent=self)
            if not dev.locked:
                btn.clicked.connect(
                    lambda _c=False, d=dev: self.device_selected.emit(
                        self._codec, self._display_name, d
                    )
                )
            self._layout.addWidget(btn)
            btn.show()
            self._rows.append(btn)

        margins = self._layout.contentsMargins()
        row_w = max((r.minimumWidth() for r in self._rows), default=120)
        for row in self._rows:
            row.setFixedWidth(row_w)
        target_w = row_w + margins.left() + margins.right()
        fit_splash_layout(self, target_w)
        self._apply_mask()
        self.update()
        return True

    def clear_hover(self) -> None:
        for row in self._rows:
            row.set_hovered(False)

    def set_hover_global_pos(self, global_pos: QPoint) -> None:
        for row in self._rows:
            if not row.isEnabled():
                continue
            local = row.mapFromGlobal(global_pos)
            row.set_hovered(row.rect().contains(local))

    def device_at_global_pos(self, global_pos: QPoint) -> HardwareEncoderDevice | None:
        for row in self._rows:
            local = row.mapFromGlobal(global_pos)
            if row.rect().contains(local):
                return row.device
        return None

    def place_beside_combo(self, combo: QComboBox) -> None:
        """Align beside the open combo popup container, flipping left if near screen edge."""
        view = combo.view()
        if view is None:
            return
        container = view.parentWidget()
        target = container if isinstance(container, QWidget) else view
        origin = target.mapToGlobal(QPoint(0, 0))
        gap = 8
        w = self.width()
        h = self.height()
        x = origin.x() + target.width() + gap
        y = origin.y()

        screen = QGuiApplication.screenAt(origin) or self.screen() or QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if avail.isValid():
                if x + w > avail.right() - 4:
                    x = origin.x() - w - gap
                x = max(avail.left() + 4, min(x, avail.right() - w - 4))
                y = max(avail.top() + 4, min(y, avail.bottom() - h - 4))
        self.move(QPoint(int(x), int(y)))


class _EncoderFlyoutComboBox(QComboBox):
    """QComboBox subclass that notifies its GPU flyout controller on popup open/close."""

    def showPopup(self) -> None:  # noqa: N802
        super().showPopup()
        ctrl = getattr(self, "_steempeg_gpu_flyout", None)
        if isinstance(ctrl, EncoderGpuFlyoutController):
            ctrl.on_popup_opened()

    def hidePopup(self) -> None:  # noqa: N802
        ctrl = getattr(self, "_steempeg_gpu_flyout", None)
        if isinstance(ctrl, EncoderGpuFlyoutController):
            ctrl.hide_now()
        super().hidePopup()


class EncoderGpuFlyoutController(QObject):
    """Attaches passive ``EncoderDeviceFlyout`` to ``combo_encoder``'s open dropdown."""

    def __init__(
        self,
        combo: QComboBox,
        *,
        get_devices: Callable[[str, str], list[HardwareEncoderDevice]],
        get_selected_id: Callable[[str, str], str],
        on_select: Callable[[str, str, HardwareEncoderDevice], None],
    ) -> None:
        super().__init__(combo)
        self._combo = combo
        self._get_devices = get_devices
        self._get_selected_id = get_selected_id
        self._on_select = on_select
        self._flyout: EncoderDeviceFlyout | None = None
        self._watched: list[QWidget] = []
        self._shown_row: int = -1

        combo.highlighted[int].connect(self._on_highlighted)

    def _ensure_flyout(self) -> EncoderDeviceFlyout:
        if self._flyout is None:
            parent_win = self._combo.window() if self._combo is not None else None
            self._flyout = EncoderDeviceFlyout(parent_win)
            self._flyout.device_selected.connect(self._handle_device_selected)
        return self._flyout

    def update_callbacks(
        self,
        *,
        get_devices: Callable[[str, str], list[HardwareEncoderDevice]],
        get_selected_id: Callable[[str, str], str],
        on_select: Callable[[str, str, HardwareEncoderDevice], None],
    ) -> None:
        self._get_devices = get_devices
        self._get_selected_id = get_selected_id
        self._on_select = on_select

    def flyout(self) -> EncoderDeviceFlyout:
        return self._ensure_flyout()

    def hide_now(self) -> None:
        self._shown_row = -1
        flyout = self._flyout
        if flyout is not None:
            try:
                flyout.clear_hover()
                if flyout.isVisible():
                    flyout.hide()
            except RuntimeError:
                self._flyout = None

    def _popup_is_open(self) -> bool:
        try:
            view = self._combo.view()
            if view is None:
                return False
            if view.isVisible():
                return True
            container = view.parentWidget()
            return container is not None and container.isVisible()
        except RuntimeError:
            return False

    def _watch_popup(self) -> None:
        try:
            view = self._combo.view()
        except RuntimeError:
            return
        if view is None:
            return
        targets: list[QWidget] = [view]
        view.setMouseTracking(True)
        viewport = view.viewport()
        if viewport is not None:
            viewport.setMouseTracking(True)
            targets.append(viewport)
        container = view.parentWidget()
        if isinstance(container, QWidget) and container is not view:
            container.setMouseTracking(True)
            targets.append(container)
        if targets == self._watched:
            return
        for widget in self._watched:
            try:
                widget.removeEventFilter(self)
            except RuntimeError:
                pass
        for widget in targets:
            try:
                widget.installEventFilter(self)
            except RuntimeError:
                pass
        self._watched = targets

    def on_popup_opened(self) -> None:
        try:
            if not self._combo.isEnabled():
                self.hide_now()
                return
        except RuntimeError:
            return
        self._watch_popup()
        self._show_under_cursor()

    def _show_under_cursor(self) -> None:
        if not self._popup_is_open():
            return
        row = self._combo.currentIndex()
        view = self._combo.view()
        if view is not None:
            viewport = view.viewport()
            if viewport is not None:
                pos = viewport.mapFromGlobal(QCursor.pos())
                if viewport.rect().contains(pos):
                    idx = view.indexAt(pos)
                    if idx.isValid():
                        row = idx.row()
        self._show_for_row(row)

    def _show_chosen(self) -> None:
        if not self._popup_is_open():
            return
        self._show_for_row(self._combo.currentIndex())

    def _cursor_in_popup_or_flyout(self, gpos: QPoint) -> bool:
        try:
            view = self._combo.view()
            container = view.parentWidget() if view is not None else None
            if isinstance(container, QWidget) and container.isVisible():
                if container.rect().contains(container.mapFromGlobal(gpos)):
                    return True
            flyout = self._flyout
            if flyout is not None and flyout.isVisible():
                if flyout.frameGeometry().contains(gpos):
                    return True
        except RuntimeError:
            return False
        return False

    def _on_highlighted(self, row: int) -> None:
        if not self._popup_is_open():
            return
        self._watch_popup()
        self._show_for_row(int(row))

    def _show_for_row(self, row: int) -> None:
        try:
            if not self._combo.isEnabled() or row < 0 or row >= self._combo.count():
                self.hide_now()
                return
            codec = str(self._combo.itemData(row, Qt.ItemDataRole.UserRole) or "")
            display = str(self._combo.itemText(row) or "")
        except RuntimeError:
            return

        devices = list(self._get_devices(codec, display) or ())
        if not devices:
            self.hide_now()
            return

        selected_id = str(self._get_selected_id(codec, display) or "")
        flyout = self._ensure_flyout()
        rebuilt = flyout.set_devices(
            codec=codec,
            display_name=display,
            devices=devices,
            selected_id=selected_id,
        )
        was_visible = flyout.isVisible()
        if was_visible and not rebuilt and self._shown_row == row:
            return

        self._shown_row = row
        flyout.place_beside_combo(self._combo)
        if not was_visible:
            flyout.show_passive()
        else:
            flyout._apply_mask()
        QTimer.singleShot(0, self._reposition_if_shown)

    def _reposition_if_shown(self) -> None:
        try:
            if self._flyout is not None and self._flyout.isVisible() and self._popup_is_open():
                self._flyout.place_beside_combo(self._combo)
        except RuntimeError:
            return

    def _handle_device_selected(
        self,
        codec: str,
        display_name: str,
        device: HardwareEncoderDevice,
        *,
        defer_hide: bool = False,
    ) -> None:
        try:
            for i in range(self._combo.count()):
                if str(self._combo.itemData(i, Qt.ItemDataRole.UserRole) or "") == codec:
                    if self._combo.currentIndex() != i:
                        self._combo.setCurrentIndex(i)
                    break
        except RuntimeError:
            return
        self._on_select(codec, display_name, device)
        self.hide_now()
        if defer_hide:
            combo = self._combo

            def _close_popup() -> None:
                try:
                    combo.hidePopup()
                except RuntimeError:
                    pass

            QTimer.singleShot(0, _close_popup)
        else:
            try:
                self._combo.hidePopup()
            except RuntimeError:
                pass

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        combo = getattr(self, "_combo", None)
        if combo is None:
            return False
        etype = event.type()
        if etype in (QEvent.Type.Hide, QEvent.Type.Close):
            try:
                view = combo.view()
                container = view.parentWidget() if view is not None else None
            except RuntimeError:
                return False
            if view is None or obj is view or obj is container or not self._popup_is_open():
                self.hide_now()
            return False

        if etype in (QEvent.Type.MouseMove, QEvent.Type.HoverMove):
            try:
                view = combo.view()
                if view is None or not self._popup_is_open():
                    return False
                gpos = QCursor.pos()
                flyout = self._flyout
                if flyout is not None and flyout.isVisible() and flyout.frameGeometry().contains(gpos):
                    flyout.set_hover_global_pos(gpos)
                    return False
                if flyout is not None:
                    flyout.clear_hover()
                viewport = view.viewport()
                if viewport is not None:
                    pos = viewport.mapFromGlobal(gpos)
                    if viewport.rect().contains(pos):
                        idx = view.indexAt(pos)
                        if idx.isValid():
                            self._show_for_row(idx.row())
            except RuntimeError:
                return False
            return False

        if etype == QEvent.Type.Leave:
            if not self._cursor_in_popup_or_flyout(QCursor.pos()):
                flyout = self._flyout
                if flyout is not None:
                    try:
                        flyout.clear_hover()
                    except RuntimeError:
                        pass
                self._show_chosen()
            return False

        if etype == QEvent.Type.MouseButtonPress and getattr(event, "button", None) is not None:
            if event.button() == Qt.MouseButton.LeftButton:
                try:
                    flyout = self._flyout
                    if flyout is not None and flyout.isVisible():
                        gpos = QCursor.pos()
                        if flyout.frameGeometry().contains(gpos):
                            dev = flyout.device_at_global_pos(gpos)
                            if dev is not None and not dev.locked:
                                self._handle_device_selected(
                                    flyout._codec,
                                    flyout._display_name,
                                    dev,
                                    defer_hide=True,
                                )
                            return True
                except RuntimeError:
                    return False
        return False


def install_encoder_gpu_flyout(
    combo: QComboBox,
    *,
    get_devices: Callable[[str, str], list[HardwareEncoderDevice]],
    get_selected_id: Callable[[str, str], str],
    on_select: Callable[[str, str, HardwareEncoderDevice], None],
) -> EncoderGpuFlyoutController:
    """Install or refresh the passive right-hand GPU/CPU flyout on ``combo`` (idempotent)."""
    if type(combo) is QComboBox:
        combo.__class__ = _EncoderFlyoutComboBox
    existing = getattr(combo, "_steempeg_gpu_flyout", None)
    if isinstance(existing, EncoderGpuFlyoutController):
        existing.update_callbacks(
            get_devices=get_devices,
            get_selected_id=get_selected_id,
            on_select=on_select,
        )
        return existing
    ctrl = EncoderGpuFlyoutController(
        combo,
        get_devices=get_devices,
        get_selected_id=get_selected_id,
        on_select=on_select,
    )
    combo._steempeg_gpu_flyout = ctrl  # type: ignore[attr-defined]
    return ctrl
