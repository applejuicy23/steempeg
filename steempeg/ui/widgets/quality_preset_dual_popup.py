"""Two-column Quality Preset popup — same chrome as Bitrate combo, two columns."""
from __future__ import annotations


from PySide6.QtCore import QEvent, QPoint, QSize, Qt
from PySide6.QtWidgets import (
    QComboBox,
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui import design_tokens as tok
from steempeg.ui.app_events import install_app_filter
from steempeg.ui.ui_density import COMFORT
from steempeg.ui.widgets.combo_chrome import _SECTION_FG, _combo_colors


def _active_dense():
    return COMFORT


def _dual_list_stylesheet() -> str:
    """Identical item chrome to ``combo_popup_item_rules`` (Bitrate popup)."""
    c = _combo_colors()
    d = _active_dense()
    h = d.combo_popup_item_h
    pv = d.combo_popup_item_pad_v
    ph = d.combo_popup_item_pad_h
    radius = 6 if d.scale >= 0.5 else 4
    border = 2 if d.scale >= 0.45 else 1
    return f"""
    QListWidget {{
        background: transparent;
        border: none;
        outline: none;
        color: {tok.TEXT_TITLE};
        font-family: {tok.FONT_APP};
        font-size: 13px;
        font-weight: bold;
        padding: 0px;
    }}
    QListWidget::item {{
        min-height: {h}px;
        padding: {pv}px {ph}px;
        border-radius: {radius}px;
        margin: 1px 2px;
        background-color: {c.popup_item_bg};
        color: {tok.TEXT_TITLE};
        border: {border}px solid transparent;
    }}
    QListWidget::item:hover {{
        background-color: {c.popup_item_hover};
        color: {c.popup_sel_fg};
        border: {border}px solid #6b5a8e;
    }}
    QListWidget::item:selected {{
        background-color: {c.popup_sel_bg};
        color: {c.popup_sel_fg};
        border: {border}px solid #b29ae7;
    }}
    """


_HEADER_H = 22
_COL_SPACING = 2


def _row_outer_height() -> int:
    """Approximate painted height of one Bitrate-style combo row."""
    d = _active_dense()
    # min-height + vertical padding + margin + border
    return int(d.combo_popup_item_h + 2 * d.combo_popup_item_pad_v + 2 + 4)


class QualityPresetDualPopup(QFrame):
    """Frameless popup: left = Standard ladder, right = Target + Custom recipes."""

    def __init__(self, combo: QComboBox):
        super().__init__(combo, Qt.WindowType.Popup)
        self._combo = combo
        self._owner = combo.window()
        combo.installEventFilter(self)
        self._owner.installEventFilter(self)
        # Keep this registration stable while handling a press. Removing an
        # application filter from the nested Hide event can let the original
        # press continue to the combo and reopen the popup on Windows.
        # Route through _AppEvents so WindowBlocked/WindowUnblocked broadcasts
        # across thousands of ClipCards never cross into Python.
        install_app_filter(
            QApplication.instance(),
            self,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
        )
        QApplication.instance().applicationStateChanged.connect(self._application_state_changed)
        self.setObjectName("QualityPresetDualPopup")
        c = _combo_colors()
        self.setStyleSheet(
            f"QFrame#QualityPresetDualPopup {{"
            f" background-color: {c.popup_bg};"
            f" border: 2px solid {c.popup_border};"
            f" border-radius: 10px; }}"
        )
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        root = QHBoxLayout(self)
        # Match QComboBox popup padding from combo_popup_item_rules.
        d = _active_dense()
        pad = max(2, d.combo_popup_item_pad_v - 2)
        root.setContentsMargins(pad + 4, pad + 2, pad + 4, pad + 4)
        root.setSpacing(8)

        self._left = self._make_column("Standard")
        self._right = self._make_column("Custom")
        root.addWidget(self._left["host"], 1)
        root.addWidget(self._right["host"], 1)

        self._left["list"].viewport().installEventFilter(self)
        self._right["list"].viewport().installEventFilter(self)
        self._deck_column = "left"


    def _application_state_changed(self, state) -> None:
        if state != Qt.ApplicationState.ApplicationActive:
            self.hide()

    def _item_at_global(
        self, global_pos: QPoint
    ) -> tuple[QListWidget | None, QListWidgetItem | None]:
        for key in ("left", "right"):
            lst = self._left["list"] if key == "left" else self._right["list"]
            vp = lst.viewport()
            if vp is None:
                continue
            local = vp.mapFromGlobal(global_pos)
            if vp.rect().contains(local):
                item = lst.itemAt(local)
                if item is not None:
                    return lst, item
        return None, None

    def _highlight_at_global(self, global_pos: QPoint) -> None:
        lst, item = self._item_at_global(global_pos)
        if lst is None or item is None:
            return
        other = self._right["list"] if lst is self._left["list"] else self._left["list"]
        if other.currentRow() != -1:
            other.setCurrentRow(-1)
        if lst.currentItem() is not item:
            lst.setCurrentItem(item)
        self._deck_column = "left" if lst is self._left["list"] else "right"

    def eventFilter(self, obj, event):  # noqa: N802
        combo = getattr(self, "_combo", None)
        owner = getattr(self, "_owner", None)
        if combo is None or owner is None:
            return False
        if self.isVisible():
            et = event.type()
            if et in (
                QEvent.Type.MouseButtonPress,
                QEvent.Type.MouseMove,
                QEvent.Type.MouseButtonRelease,
            ):
                left_vp = self._left["list"].viewport()
                right_vp = self._right["list"].viewport()
                if obj in (left_vp, right_vp):
                    gpos = (
                        event.globalPosition().toPoint()
                        if hasattr(event, "globalPosition")
                        else event.globalPos()
                    )
                    if (
                        et == QEvent.Type.MouseButtonPress
                        and event.button() == Qt.MouseButton.LeftButton
                    ):
                        self._highlight_at_global(gpos)
                        event.accept()
                        return True
                    if et == QEvent.Type.MouseMove and (
                        event.buttons() & Qt.MouseButton.LeftButton
                    ):
                        self._highlight_at_global(gpos)
                        event.accept()
                        return True
                    if (
                        et == QEvent.Type.MouseButtonRelease
                        and event.button() == Qt.MouseButton.LeftButton
                    ):
                        _lst, item = self._item_at_global(gpos)
                        if item is not None:
                            self._on_pick(item)
                        event.accept()
                        return True
        if (
            self.isVisible()
            and event.type() in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick)
            and event.button() == Qt.MouseButton.LeftButton
            and combo.rect().contains(
                combo.mapFromGlobal(event.globalPosition().toPoint())
            )
        ):
            # Native popup routing can send the opener press to its window,
            # a child, or the combo. Consume it before QComboBox can reopen.
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, True)
            stamp = event.timestamp()
            if stamp:
                combo._steempeg_quality_handled_press = (stamp, event.button())
            self.hide()
            event.accept()
            return True
        if obj in (combo, owner):
            if event.type() in (QEvent.Type.Hide, QEvent.Type.Close):
                self.hide()
            elif event.type() == QEvent.Type.WindowStateChange and owner.isMinimized():
                self.hide()
        return False

    def event(self, event):
        if event.type() == QEvent.Type.WindowDeactivate:
            # Deck's popup hold promotes this window to Tool. Clicking its
            # opener activates the owner before the mouse press arrives.
            # Keep it visible until that press can toggle it closed. Outside
            # clicks are handled by the hold filter; leaving the application
            # is handled by applicationStateChanged.
            if self.windowType() != Qt.WindowType.Tool:
                self.hide()
        return super().event(event)

    def mousePressEvent(self, event):  # noqa: N802
        if not self.rect().contains(event.position().toPoint()):
            # A Qt.Popup receives the outside press. Suppress its replay onto
            # the opener, otherwise that same press immediately opens it again.
            on_combo = self._combo.rect().contains(
                self._combo.mapFromGlobal(event.globalPosition().toPoint())
            )
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, on_combo)
            self.hide()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):  # noqa: N802
        if self.isVisible() and (event.buttons() & Qt.MouseButton.LeftButton):
            gpos = event.globalPosition().toPoint()
            self._highlight_at_global(gpos)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if self.isVisible() and event.button() == Qt.MouseButton.LeftButton:
            gpos = event.globalPosition().toPoint()
            _lst, item = self._item_at_global(gpos)
            if item is not None:
                self._on_pick(item)
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def _make_column(self, title: str) -> dict:
        host = QWidget()
        lay = QVBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(_COL_SPACING)

        # Match Final Render Details caption font (tok.FONT_APP / 14px bold / purple).
        ph = _active_dense().combo_popup_item_pad_h
        hdr = QLabel(title)
        hdr.setContentsMargins(ph + 2, 0, 0, 0)
        hdr.setAlignment(
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )
        hdr.setStyleSheet(
            f"QLabel {{ color: {_SECTION_FG.name()}; background: transparent;"
            f" font-family: {tok.FONT_APP}; font-size: 14px; font-weight: bold; }}"
        )
        hdr.setFixedHeight(_HEADER_H)

        lst = QListWidget()
        lst.setStyleSheet(_dual_list_stylesheet())
        lst.setIconSize(QSize(16, 16))
        lst.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lst.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        lst.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        lst.setSpacing(0)
        lst.setUniformItemSizes(True)
        lst.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.MinimumExpanding
        )
        lay.addWidget(hdr, 0)
        lay.addWidget(lst, 1)
        return {"host": host, "list": lst, "header": hdr}

    def rebuild(self) -> None:
        """Fill columns from the combo model (UserRole kinds)."""
        left = self._left["list"]
        right = self._right["list"]
        left.clear()
        right.clear()
        combo = self._combo
        current = combo.currentIndex()
        active_custom = (
            getattr(combo, "_steempeg_active_custom_preset", None) or ""
        ).strip()
        row_h = _row_outer_height()
        active_right_item: QListWidgetItem | None = None
        for i in range(combo.count()):
            meta = combo.itemData(i, Qt.ItemDataRole.UserRole)
            if not isinstance(meta, dict):
                continue
            kind = str(meta.get("kind") or "")
            if kind == "header":
                continue
            text = combo.itemText(i)
            name = str(meta.get("name") or "").strip()
            # ✓ only for explicitly applied Custom recipes (never Target).
            if kind == "custom" and active_custom and name == active_custom:
                starred = text.startswith("★ ")
                text = f"✓ ★ {name}" if starred else f"✓ {name}"
            item = QListWidgetItem(text)
            item.setIcon(combo.itemIcon(i))
            item.setData(Qt.ItemDataRole.UserRole, i)
            item.setSizeHint(QSize(0, row_h))
            if kind in ("custom", "target"):
                right.addItem(item)
                if kind == "custom" and name == active_custom:
                    active_right_item = item
                elif i == current and active_right_item is None:
                    right.setCurrentItem(item)
            elif kind == "standard":
                left.addItem(item)
                if i == current:
                    left.setCurrentItem(item)
        # Prefer highlighting the checked Custom recipe over a drifted Standard row.
        # setCurrentRow(-1) drops the other column's current item. clearSelection
        # leaves it, and the next ▲▼ would walk the hidden column and snap back.
        if active_right_item is not None:
            right.setCurrentItem(active_right_item)
            left.setCurrentRow(-1)
            self._deck_column = "right"
        elif right.currentItem() is not None and left.currentItem() is None:
            self._deck_column = "right"
        else:
            right.setCurrentRow(-1)
            self._deck_column = "left"

    def present(self) -> None:
        self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay, False)
        # Render Settings can borrow this same combo into a floating dialog.
        owner = self._combo.window()
        if owner is not self._owner:
            try:
                self._owner.removeEventFilter(self)
            except RuntimeError:
                pass
            self._owner = owner
            owner.installEventFilter(self)
            handle = self.windowHandle()
            if handle is not None and owner.windowHandle() is not None:
                handle.setTransientParent(owner.windowHandle())
        # Refresh QSS in case theme tokens changed since construct.
        sheet = _dual_list_stylesheet()
        self._left["list"].setStyleSheet(sheet)
        self._right["list"].setStyleSheet(sheet)
        c = _combo_colors()
        self.setStyleSheet(
            f"QFrame#QualityPresetDualPopup {{"
            f" background-color: {c.popup_bg};"
            f" border: 2px solid {c.popup_border};"
            f" border-radius: 10px; }}"
        )

        self.rebuild()
        combo = self._combo
        col_w = max(260, combo.width())
        width = col_w * 2 + 28
        left_list = self._left["list"]
        right_list = self._right["list"]
        left_n = left_list.count()
        right_n = right_list.count()
        rows = max(left_n, right_n, 1)
        left_hint = left_list.sizeHintForRow(0) if left_n > 0 else 0
        right_hint = right_list.sizeHintForRow(0) if right_n > 0 else 0
        eff_row_h = max(_row_outer_height(), left_hint, right_hint)
        # Ensure the bottom item border and margin are never clipped.
        list_h = rows * eff_row_h + 6
        content_h = _HEADER_H + _COL_SPACING + list_h
        d = _active_dense()
        pad = max(2, d.combo_popup_item_pad_v - 2)
        chrome_h = (pad + 2) + (pad + 4) + 4
        full_height = content_h + chrome_h
        height = full_height

        screen = combo.screen()
        if screen is not None:
            geo = screen.availableGeometry()
            height = min(full_height, max(180, geo.height() - 48))
        need_scroll = full_height > height
        policy = (
            Qt.ScrollBarPolicy.ScrollBarAsNeeded
            if need_scroll
            else Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        left_list.setVerticalScrollBarPolicy(policy)
        right_list.setVerticalScrollBarPolicy(policy)
        avail_list_h = max(eff_row_h, height - chrome_h - _HEADER_H - _COL_SPACING)
        left_list.setFixedHeight(avail_list_h)
        right_list.setFixedHeight(avail_list_h)

        self.resize(width, height)

        below = combo.mapToGlobal(QPoint(0, combo.height()))
        if screen is not None:
            geo = screen.availableGeometry()
            x = min(below.x(), geo.right() - width - 4)
            x = max(geo.left() + 4, x)
            y = below.y() + 2
            if y + height > geo.bottom():
                y = max(geo.top() + 4, below.y() - height - 2)
            self.move(x, y)
        else:
            self.move(below)
        self.show()
        self._steempeg_popup_opener = combo
        self.raise_()
        if self.windowType() != Qt.WindowType.Tool:
            self.activateWindow()

    def deck_navigate(self, button_name: str) -> bool:
        """Move the highlight. The combo value changes only on A.

        ▲▼ stays in the column. ◀▶ switches Standard and Custom.
        """
        if button_name == "left":
            self._focus_column("left")
            return True
        if button_name == "right":
            self._focus_column("right")
            return True
        active = self._deck_active_list()
        if active is None or active.count() <= 0:
            return True
        if button_name not in ("up", "down"):
            return True
        delta = -1 if button_name == "up" else 1
        row = active.currentRow()
        if row < 0:
            row = 0
        else:
            nxt = row + delta
            if nxt < 0 or nxt >= active.count():
                return True
            row = nxt
        active.setCurrentRow(row)
        item = active.currentItem()
        if item is not None:
            active.scrollToItem(item)
        return True

    def deck_confirm(self) -> bool:
        """A — apply the highlighted row and close."""
        active = self._deck_active_list()
        if active is None:
            self.hide()
            return True
        item = active.currentItem()
        if item is None and active.count() > 0:
            active.setCurrentRow(0)
            item = active.currentItem()
        if item is not None:
            self._on_pick(item)
        else:
            self.hide()
        return True

    def _deck_active_list(self) -> QListWidget | None:
        """The column the pad is in. The other column's current item is ignored."""
        left = self._left["list"]
        right = self._right["list"]
        if getattr(self, "_deck_column", "left") == "right" and right.count() > 0:
            return right
        if left.count() > 0:
            return left
        if right.count() > 0:
            return right
        return None

    def _focus_column(self, which: str) -> None:
        """Highlight one column and clear the other so ▲▼ cannot snap back."""
        left = self._left["list"]
        right = self._right["list"]
        target = left if which == "left" else right
        other = right if which == "left" else left
        if target.count() <= 0:
            return
        row = target.currentRow()
        if row < 0:
            other_row = other.currentRow()
            row = other_row if other_row >= 0 else 0
            row = min(row, target.count() - 1)
        other.setCurrentRow(-1)
        target.setCurrentRow(row)
        item = target.currentItem()
        if item is not None:
            target.scrollToItem(item)
        self._deck_column = which

    def _on_pick(self, item: QListWidgetItem) -> None:
        idx = item.data(Qt.ItemDataRole.UserRole)
        if idx is None:
            return
        combo = self._combo
        idx = int(idx)
        prev = combo.currentIndex()
        # Release the popup grab before selection callbacks rebuild settings
        # or open another combo/dialog.
        self.hide()
        combo.setCurrentIndex(idx)
        text = combo.currentText()
        if idx == prev:
            combo.currentTextChanged.emit(text)
        try:
            combo.activated.emit(idx)
        except Exception:
            pass


class DualColumnQualityCombo(QComboBox):
    """QComboBox whose dropdown is Standard | Custom side-by-side."""

    def mousePressEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            popup = getattr(self, "_steempeg_dual_popup", None)
            stamp = event.timestamp()
            press = (stamp, event.button())
            if stamp and getattr(self, "_steempeg_quality_handled_press", None) == press:
                # Windows can deliver a QWindow press and then a QWidget
                # double-click for that same physical press, even after the
                # application filter consumed the first event.
                event.accept()
                return
            if stamp:
                self._steempeg_quality_handled_press = press
            if self.isEnabled():
                self.setFocus(Qt.FocusReason.MouseFocusReason)
                self.showPopup()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):  # noqa: N802
        # A fast second click arrives as a double-click, not another press.
        self.mousePressEvent(event)

    def mouseReleaseEvent(self, event):  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def showPopup(self) -> None:
        popup = getattr(self, "_steempeg_dual_popup", None)
        if popup is not None and popup.isVisible():
            popup.hide()
            return
        if popup is None:
            popup = QualityPresetDualPopup(self)
            self._steempeg_dual_popup = popup
        popup.present()

    def hidePopup(self) -> None:
        popup = getattr(self, "_steempeg_dual_popup", None)
        if popup is not None and popup.isVisible():
            popup.hide()
        # Skip super().hidePopup() — avoids native list flashing into the field.


def install_quality_preset_dual_popup(combo: QComboBox | None) -> None:
    """Promote ``combo_quality`` to the dual-column popup subclass."""
    if combo is None:
        return
    if isinstance(combo, DualColumnQualityCombo):
        return
    combo.__class__ = DualColumnQualityCombo
