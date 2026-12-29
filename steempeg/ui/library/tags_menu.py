"""Tags manager and quick-filter popup panel matching FilterMenu chrome.

Uses strictly inline controls (collapsible preset swatches + hex input, inline
rename line edit, and two-click inline delete confirmation) so no modal dialog
ever disrupts the ``Qt.Popup`` grab on Windows, Linux, or Wayland.
"""
from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QEvent, QSize, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.library_tags import (
    TAG_COLOR_PRESETS,
    LibraryTagStore,
    TagDef,
    normalize_hex_color,
)
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.library.library_styles import scrollbar_qss_suppress
from steempeg.ui.widgets.tags_pill_button import build_tag_dot_icon
from steempeg.ui.widgets.vertical_scrollbar import (
    ensure_steempg_vertical_scrollbar,
    filters_games_scrollbar_chrome,
)

_MAX_TAG_NAME_LEN = 32
_MAX_SCROLL_H = 280


def _swatch_button_style(color: str, *, selected: bool, side: int) -> str:
    qc = normalize_hex_color(color)
    border = "#ffffff" if selected else "#555555"
    bw = 2 if selected else 1
    rad = side // 2
    return (
        f"QPushButton {{ background-color: {qc}; border: {bw}px solid {border}; "
        f"border-radius: {rad}px; padding: 0px; }}"
        f"QPushButton:hover {{ border: 2px solid #ffffff; }}"
    )


def _line_edit_style(*, compact: bool, radius: int = 8) -> str:
    p = ut.active_palette()
    font = 11 if compact else 12
    pad_v = 2 if compact else 4
    pad_h = 6 if compact else 8
    min_h = 20 if compact else 24
    return f"""
        QLineEdit {{
            background-color: {p.bg_elevated};
            color: #e8e8e8;
            border: 1px solid {p.border_card};
            border-radius: {radius}px;
            font-family: {tok.FONT_APP};
            font-size: {font}px;
            font-weight: 600;
            padding: {pad_v}px {pad_h}px;
            min-height: {min_h}px;
            selection-background-color: #6b5a8e;
        }}
        QLineEdit:focus {{
            border: 1px solid #b29ae7;
        }}
    """


class _InlineColorPicker(QWidget):
    """Row of 12 preset circular swatches plus a compact ``#RRGGBB`` hex input."""

    color_picked = Signal(str)

    def __init__(self, initial_color: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._current = normalize_hex_color(initial_color)
        self._swatch_btns: dict[str, QPushButton] = {}
        self.setStyleSheet("background: transparent;")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 4, 0, 2)
        outer.setSpacing(5)

        row_top = QHBoxLayout()
        row_top.setContentsMargins(0, 0, 0, 0)
        row_top.setSpacing(5)
        for color in TAG_COLOR_PRESETS[:6]:
            row_top.addWidget(self._make_swatch(color))
        row_top.addStretch(1)

        row_bot = QHBoxLayout()
        row_bot.setContentsMargins(0, 0, 0, 0)
        row_bot.setSpacing(5)
        for color in TAG_COLOR_PRESETS[6:]:
            row_bot.addWidget(self._make_swatch(color))
        row_bot.addStretch(1)

        self._hex_edit = QLineEdit(self._current)
        self._hex_edit.setMaxLength(7)
        self._hex_edit.setFixedWidth(74)
        self._hex_edit.setPlaceholderText("#b29ae7")
        self._hex_edit.setStyleSheet(_line_edit_style(compact=True, radius=6))
        self._hex_edit.returnPressed.connect(self._commit_hex)
        self._hex_edit.textEdited.connect(self._on_hex_edited)
        row_bot.addWidget(self._hex_edit)

        outer.addLayout(row_top)
        outer.addLayout(row_bot)

    def _make_swatch(self, color: str) -> QPushButton:
        side = 18
        btn = QPushButton()
        btn.setFixedSize(side, side)
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip(color)
        btn.setStyleSheet(
            _swatch_button_style(color, selected=(color == self._current), side=side)
        )
        btn.clicked.connect(lambda _c=False, col=color: self._select_preset(col))
        self._swatch_btns[color.lower()] = btn
        return btn

    def set_color(self, color: str) -> None:
        self._current = normalize_hex_color(color)
        self._hex_edit.blockSignals(True)
        self._hex_edit.setText(self._current)
        self._hex_edit.blockSignals(False)
        for col, btn in self._swatch_btns.items():
            ut.set_stylesheet_if_changed(
                btn, _swatch_button_style(col, selected=(col == self._current), side=18)
            )

    def _select_preset(self, color: str) -> None:
        self.set_color(color)
        self.color_picked.emit(self._current)

    def _on_hex_edited(self, text: str) -> None:
        cleaned = text.strip()
        if cleaned and not cleaned.startswith("#") and len(cleaned) == 6:
            cleaned = "#" + cleaned
        if len(cleaned) == 7:
            norm = normalize_hex_color(cleaned, fallback="")
            if norm:
                self._current = norm
                for col, btn in self._swatch_btns.items():
                    ut.set_stylesheet_if_changed(
                        btn, _swatch_button_style(col, selected=(col == norm), side=18)
                    )
                self.color_picked.emit(norm)

    def _commit_hex(self) -> None:
        norm = normalize_hex_color(self._hex_edit.text(), fallback=self._current)
        self.set_color(norm)
        self.color_picked.emit(norm)


class _TagRowWidget(QFrame):
    """Single tag entry: color dot + clickable filter label + inline rename/delete."""

    filter_clicked = Signal(str)
    rename_requested = Signal(str, str)
    recolor_requested = Signal(str, str)
    delete_requested = Signal(str)
    layout_changed = Signal()

    def __init__(
        self,
        tag: TagDef,
        *,
        count: int,
        usage_total: int,
        active: bool,
        compact: bool,
        on_error: Callable[[str], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.tag = tag
        self._count = int(count)
        self._usage_total = int(usage_total)
        self._active = bool(active)
        self._compact = bool(compact)
        self._on_error = on_error
        self._confirming_delete = False
        self._editing = False
        self.setObjectName("TagRowFrame")
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._apply_row_style()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(6, 4, 6, 4)
        outer.setSpacing(4)

        main_row = QHBoxLayout()
        main_row.setContentsMargins(0, 0, 0, 0)
        main_row.setSpacing(6)

        self.btn_color = QPushButton()
        self.btn_color.setFixedSize(18, 18)
        self.btn_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_color.setToolTip("Change tag color")
        self.btn_color.setIcon(build_tag_dot_icon(tag.color, 12))
        self.btn_color.setIconSize(QSize(12, 12))
        self.btn_color.setStyleSheet(
            "QPushButton { background: transparent; border: 1px solid transparent; "
            "border-radius: 9px; padding: 0px; }"
            "QPushButton:hover { border: 1px solid #888888; background: rgba(255,255,255,15); }"
        )
        self.btn_color.clicked.connect(self._toggle_color_picker)
        main_row.addWidget(self.btn_color, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_filter = QPushButton()
        self.btn_filter.setObjectName("TagRowFilterBtn")
        self.btn_filter.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_filter.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.btn_filter.setText(self._row_label_text())
        self.btn_filter.setToolTip(
            f"Click to filter by '{tag.name}' (click again to clear)"
        )
        self._apply_filter_btn_style()
        self.btn_filter.clicked.connect(lambda: self.filter_clicked.emit(self.tag.id))
        main_row.addWidget(self.btn_filter, 1)

        self.rename_edit = QLineEdit(tag.name)
        self.rename_edit.setMaxLength(_MAX_TAG_NAME_LEN)
        self.rename_edit.setStyleSheet(_line_edit_style(compact=True, radius=6))
        self.rename_edit.hide()
        self.rename_edit.installEventFilter(self)
        self.rename_edit.returnPressed.connect(self._commit_rename)
        main_row.addWidget(self.rename_edit, 1)

        self.btn_rename = QPushButton("✎")
        self.btn_rename.setFixedSize(22, 22)
        self.btn_rename.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_rename.setToolTip("Rename tag")
        self.btn_rename.setStyleSheet(self._mini_icon_btn_style())
        self.btn_rename.clicked.connect(self.begin_rename)
        main_row.addWidget(self.btn_rename, 0, Qt.AlignmentFlag.AlignVCenter)

        self.btn_delete = QPushButton("×")
        self.btn_delete.setFixedSize(22, 22)
        self.btn_delete.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_delete.setToolTip("Delete tag")
        self.btn_delete.setStyleSheet(self._mini_delete_btn_style(confirm=False))
        self.btn_delete.clicked.connect(self._on_delete_clicked)
        main_row.addWidget(self.btn_delete, 0, Qt.AlignmentFlag.AlignVCenter)

        outer.addLayout(main_row)

        self._color_picker = _InlineColorPicker(tag.color, self)
        self._color_picker.hide()
        self._color_picker.color_picked.connect(self._on_color_picked)
        outer.addWidget(self._color_picker)

    def _row_label_text(self) -> str:
        return f"{self.tag.name}  ({self._count})"

    def _apply_row_style(self) -> None:
        p = ut.active_palette()
        if self._active:
            qc = QColor(normalize_hex_color(self.tag.color))
            bg = f"rgba({qc.red()}, {qc.green()}, {qc.blue()}, 40)"
            border = qc.name()
        else:
            bg = p.button_secondary_bg
            border = p.border_card
        ut.set_stylesheet_if_changed(
            self,
            f"""
            QFrame#TagRowFrame {{
                background-color: {bg};
                border: 1px solid {border};
                border-radius: 10px;
            }}
        """,
        )

    def _apply_filter_btn_style(self) -> None:
        font_px = 11 if self._compact else 12
        fg = "#ffffff" if self._active else "#e0e0e0"
        ut.set_stylesheet_if_changed(
            self.btn_filter,
            f"""
            QPushButton#TagRowFilterBtn {{
                background: transparent;
                border: none;
                color: {fg};
                font-family: {tok.FONT_APP};
                font-size: {font_px}px;
                font-weight: bold;
                text-align: left;
                padding: 2px 2px;
            }}
            QPushButton#TagRowFilterBtn:hover {{
                color: #ffffff;
            }}
        """,
        )

    def _mini_icon_btn_style(self) -> str:
        return f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 6px;
                color: #9e9e9e;
                font-family: {tok.FONT_APP};
                font-size: 13px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(255, 255, 255, 22);
                color: #ffffff;
            }}
        """

    def _mini_delete_btn_style(self, *, confirm: bool) -> str:
        if confirm:
            return f"""
                QPushButton {{
                    background-color: rgba(224, 85, 85, 65);
                    border: 1px solid #ff7777;
                    border-radius: 6px;
                    color: #ff9999;
                    font-family: {tok.FONT_APP};
                    font-size: 10px;
                    font-weight: bold;
                    padding: 0px 6px;
                }}
                QPushButton:hover {{
                    background-color: rgba(224, 85, 85, 110);
                    color: #ffffff;
                }}
            """
        return f"""
            QPushButton {{
                background: transparent;
                border: none;
                border-radius: 6px;
                color: #9e9e9e;
                font-family: {tok.FONT_APP};
                font-size: 14px;
                font-weight: bold;
                padding: 0px;
            }}
            QPushButton:hover {{
                background-color: rgba(224, 85, 85, 45);
                color: #ff7777;
            }}
        """

    def _toggle_color_picker(self) -> None:
        self._reset_delete_confirm()
        self._color_picker.set_color(self.tag.color)
        self._color_picker.setVisible(not self._color_picker.isVisible())
        self.updateGeometry()
        self.layout_changed.emit()

    def _on_color_picked(self, color: str) -> None:
        self.recolor_requested.emit(self.tag.id, color)

    def begin_rename(self) -> None:
        self._reset_delete_confirm()
        self._editing = True
        self.btn_filter.hide()
        self.rename_edit.setText(self.tag.name)
        self.rename_edit.show()
        self.rename_edit.setFocus()
        self.rename_edit.selectAll()

    def _cancel_rename(self) -> None:
        self._editing = False
        self.rename_edit.hide()
        self.btn_filter.show()
        self._on_error("")

    def _commit_rename(self) -> None:
        if not self._editing:
            return
        new_name = self.rename_edit.text().strip()
        if not new_name:
            self._on_error("Tag name cannot be empty.")
            return
        self._editing = False
        self.rename_edit.hide()
        self.btn_filter.show()
        self.rename_requested.emit(self.tag.id, new_name)

    def _reset_delete_confirm(self) -> None:
        if not self._confirming_delete:
            return
        self._confirming_delete = False
        self.btn_delete.setText("×")
        self.btn_delete.setFixedSize(22, 22)
        self.btn_delete.setStyleSheet(self._mini_delete_btn_style(confirm=False))

    def _on_delete_clicked(self) -> None:
        if self._usage_total > 0 and not self._confirming_delete:
            self._confirming_delete = True
            self.btn_delete.setText("Delete?")
            self.btn_delete.setFixedHeight(22)
            self.btn_delete.setMinimumWidth(52)
            self.btn_delete.setMaximumWidth(64)
            self.btn_delete.setStyleSheet(self._mini_delete_btn_style(confirm=True))
            return
        self.delete_requested.emit(self.tag.id)

    def eventFilter(self, source, event) -> bool:  # noqa: N802
        if source is self.rename_edit and event.type() == QEvent.Type.KeyPress:
            if isinstance(event, QKeyEvent) and event.key() == Qt.Key.Key_Escape:
                self._cancel_rename()
                return True
        return super().eventFilter(source, event)


class TagsMenu(QWidget):
    """Popup panel to create/manage tags and quick-filter the open library tab."""

    tags_changed = Signal()
    tag_filter_toggled = Signal(str)
    tag_filter_cleared = Signal()
    closed = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(360)

        self.app = None
        self._scope = "clips"
        self._active_tag_ids: set[str] | None = None
        self._item_counts: dict[str, int] = {}
        self._pending_assign: tuple[str, list[str]] | None = None
        self._compact = False
        self._max_avail_h = 520
        self._create_color = TAG_COLOR_PRESETS[7]
        self._rows: list[_TagRowWidget] = []

        self.container = QFrame(self)
        self.container.setObjectName("MainFilterContainer")

        outer = QVBoxLayout(self)
        outer.setContentsMargins(8, 8, 8, 8)
        outer.addWidget(self.container)
        self._outer_layout = outer

        inner = QVBoxLayout(self.container)
        inner.setContentsMargins(12, 12, 12, 12)
        inner.setSpacing(8)
        inner.setAlignment(Qt.AlignmentFlag.AlignTop)
        self._inner_layout = inner

        # --- Capsule 1: Create tag ---
        self._create_capsule = QFrame()
        self._create_capsule.setObjectName("CategoryCapsule")
        self._create_capsule.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        create_lay = QVBoxLayout(self._create_capsule)
        create_lay.setContentsMargins(12, 10, 12, 10)
        create_lay.setSpacing(6)

        self._create_title = QLabel("🏷️ Create tag")
        self._create_title.setObjectName("CategoryTitle")
        create_lay.addWidget(self._create_title)

        create_row = QHBoxLayout()
        create_row.setContentsMargins(0, 0, 0, 0)
        create_row.setSpacing(6)

        self.btn_create_color = QPushButton()
        self.btn_create_color.setFixedSize(26, 26)
        self.btn_create_color.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_create_color.setToolTip("Pick tag color")
        self.btn_create_color.clicked.connect(self._toggle_create_color_picker)
        create_row.addWidget(self.btn_create_color, 0, Qt.AlignmentFlag.AlignVCenter)

        self.input_new_tag = QLineEdit()
        self.input_new_tag.setPlaceholderText("New tag name...")
        self.input_new_tag.setMaxLength(_MAX_TAG_NAME_LEN)
        self.input_new_tag.textChanged.connect(self._sync_add_button_enabled)
        self.input_new_tag.returnPressed.connect(self._create_tag)
        create_row.addWidget(self.input_new_tag, 1)

        self.btn_add_tag = QPushButton("+ Add")
        self.btn_add_tag.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_add_tag.setEnabled(False)
        self.btn_add_tag.clicked.connect(self._create_tag)
        create_row.addWidget(self.btn_add_tag, 0, Qt.AlignmentFlag.AlignVCenter)
        create_lay.addLayout(create_row)

        self._create_color_picker = _InlineColorPicker(self._create_color, self)
        self._create_color_picker.hide()
        self._create_color_picker.color_picked.connect(self._set_create_color)
        create_lay.addWidget(self._create_color_picker)

        self._pending_label = QLabel("")
        self._pending_label.setWordWrap(True)
        self._pending_label.setStyleSheet(
            f"color: #b29ae7; font-size: 11px; font-family: {tok.FONT_APP}; "
            "background: transparent; border: none;"
        )
        self._pending_label.hide()
        create_lay.addWidget(self._pending_label)

        self._error_label = QLabel("")
        self._error_label.setWordWrap(True)
        self._error_label.setStyleSheet(
            f"color: #ff7777; font-size: 11px; font-family: {tok.FONT_APP}; "
            "background: transparent; border: none;"
        )
        self._error_label.hide()
        create_lay.addWidget(self._error_label)

        inner.addWidget(self._create_capsule)

        # --- Capsule 2: Tag list ---
        self._list_capsule = QFrame()
        self._list_capsule.setObjectName("CategoryCapsule")
        self._list_capsule.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum
        )
        list_lay = QVBoxLayout(self._list_capsule)
        list_lay.setContentsMargins(12, 10, 12, 10)
        list_lay.setSpacing(6)
        list_lay.setAlignment(Qt.AlignmentFlag.AlignTop)

        header_row = QHBoxLayout()
        header_row.setContentsMargins(0, 0, 0, 0)
        header_row.setSpacing(6)

        self._list_title = QLabel("Tags (0)")
        self._list_title.setObjectName("CategoryTitle")
        header_row.addWidget(self._list_title, 1)

        self.btn_show_all = QPushButton("Show all")
        self.btn_show_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_show_all.clicked.connect(self.tag_filter_cleared.emit)
        self.btn_show_all.hide()
        header_row.addWidget(self.btn_show_all, 0, Qt.AlignmentFlag.AlignVCenter)
        list_lay.addLayout(header_row)

        self._rows_host = QWidget()
        self._rows_host.setStyleSheet("background: transparent;")
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.setSpacing(5)
        self._rows_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self._scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            + scrollbar_qss_suppress(width=8)
        )
        ensure_steempg_vertical_scrollbar(
            self._scroll, chrome=filters_games_scrollbar_chrome()
        )
        self._scroll.setWidget(self._rows_host)
        list_lay.addWidget(self._scroll)

        inner.addWidget(self._list_capsule)
        self.apply_density(None)

    def hideEvent(self, event) -> None:  # noqa: N802
        super().hideEvent(event)
        self.closed.emit()

    def _tag_store(self) -> LibraryTagStore | None:
        return getattr(self.app, "tag_store", None) if self.app is not None else None

    def _set_error(self, message: str) -> None:
        text = str(message or "").strip()
        self._error_label.setText(text)
        self._error_label.setVisible(bool(text))
        self._pack_height()

    def _sync_add_button_enabled(self) -> None:
        self.btn_add_tag.setEnabled(bool(self.input_new_tag.text().strip()))
        if self._error_label.isVisible():
            self._set_error("")

    def _set_create_color(self, color: str) -> None:
        self._create_color = normalize_hex_color(color)
        self.btn_create_color.setStyleSheet(
            _swatch_button_style(self._create_color, selected=True, side=26)
        )

    def _toggle_create_color_picker(self) -> None:
        self._create_color_picker.set_color(self._create_color)
        self._create_color_picker.setVisible(not self._create_color_picker.isVisible())
        self._pack_height()

    def apply_density(self, dense) -> None:
        compact = bool(getattr(dense, "compact", False))
        self._compact = compact
        self.setFixedWidth(320 if compact else 360)

        outer_m = 6 if compact else 8
        inner_m = 8 if compact else 12
        gap = 6 if compact else 8
        pill_r = 10 if compact else 14
        title_font = 11 if compact else 13
        btn_font = 11 if compact else 12

        self._outer_layout.setContentsMargins(outer_m, outer_m, outer_m, outer_m)
        self._inner_layout.setContentsMargins(inner_m, inner_m, inner_m, inner_m)
        self._inner_layout.setSpacing(gap)

        ut.set_stylesheet_if_changed(
            self.container, ut.filter_menu_container_stylesheet(radius=pill_r + 2)
        )
        cap_style = ut.filter_menu_capsule_stylesheet(
            radius=pill_r, title_font=title_font
        )
        for cap in (self._create_capsule, self._list_capsule):
            ut.set_stylesheet_if_changed(cap, cap_style)

        ut.set_stylesheet_if_changed(
            self.input_new_tag, _line_edit_style(compact=compact)
        )
        self._set_create_color(self._create_color)

        add_style = ut.tags_add_button_stylesheet(
            font=btn_font,
            pad_v=3 if compact else 4,
            pad_h=9 if compact else 12,
            min_h=20 if compact else 24,
            radius=8,
            border=1 if compact else 2,
        )
        ut.set_stylesheet_if_changed(self.btn_add_tag, add_style)
        ut.set_stylesheet_if_changed(
            self.btn_show_all,
            f"""
            QPushButton {{
                background: transparent;
                border: 1px solid #555555;
                border-radius: 8px;
                color: #cccccc;
                font-family: {tok.FONT_APP};
                font-size: 11px;
                font-weight: bold;
                padding: 2px 8px;
            }}
            QPushButton:hover {{
                border-color: #b29ae7;
                color: #ffffff;
            }}
            """,
        )

    def refresh(
        self,
        app_window,
        *,
        scope: str,
        active_tag_ids: set[str] | None,
        item_counts: dict[str, int],
        pending_assign: tuple[str, list[str]] | None = None,
    ) -> None:
        self.app = app_window
        self._scope = str(scope or "clips")
        self._active_tag_ids = set(active_tag_ids) if active_tag_ids is not None else None
        self._item_counts = dict(item_counts or {})
        self._pending_assign = pending_assign

        store = self._tag_store()
        if store is not None:
            self._set_create_color(store.next_preset_color())

        if pending_assign and pending_assign[1]:
            n = len(pending_assign[1])
            noun = "item" if n == 1 else "items"
            self._pending_label.setText(f"Will be added to {n} selected {noun}.")
            self._pending_label.show()
        else:
            self._pending_label.hide()

        self._error_label.hide()
        self._sync_add_button_enabled()
        self._rebuild_rows()
        self._pack_height()

    def _clear_rows(self) -> None:
        self._rows.clear()
        while self._rows_layout.count():
            item = self._rows_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._rows_layout.invalidate()

    def _rebuild_rows(self) -> None:
        self._clear_rows()
        store = self._tag_store()
        tags = store.list_tags() if store is not None else []
        self._list_title.setText(f"Tags ({len(tags)})")
        has_active_filter = bool(self._active_tag_ids is not None)
        self.btn_show_all.setVisible(has_active_filter)

        if not tags:
            empty = QLabel("No tags yet — create one above.")
            empty.setWordWrap(True)
            empty.setStyleSheet(
                f"color: #888888; font-size: 12px; font-family: {tok.FONT_APP}; "
                "background: transparent; border: none; padding: 6px 2px;"
            )
            self._rows_layout.addWidget(empty)
            empty.show()
            return

        active_set = self._active_tag_ids or set()
        for tag in tags:
            row = _TagRowWidget(
                tag,
                count=int(self._item_counts.get(tag.id, 0)),
                usage_total=store.total_usage_count(tag.id) if store is not None else 0,
                active=(tag.id in active_set),
                compact=self._compact,
                on_error=self._set_error,
                parent=self._rows_host,
            )
            row.filter_clicked.connect(self.tag_filter_toggled.emit)
            row.rename_requested.connect(self._on_rename_tag)
            row.recolor_requested.connect(self._on_recolor_tag)
            row.delete_requested.connect(self._on_delete_tag)
            row.layout_changed.connect(self._pack_height)
            self._rows_layout.addWidget(row)
            row.show()
            self._rows.append(row)

    def _create_tag(self) -> None:
        store = self._tag_store()
        if store is None:
            return
        name = self.input_new_tag.text().strip()
        if not name:
            return
        try:
            tag = store.create_tag(name, color=self._create_color)
        except ValueError as exc:
            self._set_error(str(exc))
            return

        if self._pending_assign and self._pending_assign[1]:
            assign_scope, assign_paths = self._pending_assign
            store.set_tag_on_items(assign_scope, assign_paths, tag.id, True)
            self._pending_assign = None
            self._pending_label.hide()

        self.input_new_tag.clear()
        self._create_color_picker.hide()
        self._set_create_color(store.next_preset_color())
        self._set_error("")
        self.tags_changed.emit()

    def _on_rename_tag(self, tag_id: str, new_name: str) -> None:
        store = self._tag_store()
        if store is None:
            return
        try:
            store.rename_tag(tag_id, new_name)
        except ValueError as exc:
            self._set_error(str(exc))
            return
        self._set_error("")
        self.tags_changed.emit()

    def _on_recolor_tag(self, tag_id: str, color: str) -> None:
        store = self._tag_store()
        if store is None:
            return
        store.recolor_tag(tag_id, color)
        self.tags_changed.emit()

    def _on_delete_tag(self, tag_id: str) -> None:
        store = self._tag_store()
        if store is None:
            return
        store.delete_tag(tag_id)
        self._set_error("")
        self.tags_changed.emit()

    def set_content_max_height(self, max_h: int) -> None:
        self._max_avail_h = max(180, int(max_h))
        self._pack_height()

    def _pack_height(self) -> None:
        # Unlock any previous fixed height before re-measuring capsules.
        self.setMinimumHeight(0)
        self.setMaximumHeight(16777215)

        self._rows_layout.invalidate()
        self._rows_layout.activate()
        spacing = max(0, int(self._rows_layout.spacing()))
        visible_heights: list[int] = []
        for i in range(self._rows_layout.count()):
            item = self._rows_layout.itemAt(i)
            w = item.widget() if item is not None else None
            if w is None:
                continue
            w_lay = w.layout()
            if w_lay is not None:
                w_lay.invalidate()
                w_lay.activate()
            visible_heights.append(max(1, int(w.sizeHint().height())))
        if visible_heights:
            rows_h = sum(visible_heights) + spacing * (len(visible_heights) - 1) + 4
        else:
            rows_h = 36
        rows_h = max(36, rows_h)

        max_scroll = min(_MAX_SCROLL_H, max(72, self._max_avail_h - 170))
        scroll_h = min(rows_h, max_scroll)
        self._rows_host.setMinimumHeight(0)
        self._rows_host.adjustSize()
        self._scroll.setFixedHeight(scroll_h)
        if rows_h <= max_scroll:
            bar = self._scroll.verticalScrollBar()
            if bar is not None:
                bar.setValue(0)

        for lay in (
            self._create_capsule.layout(),
            self._list_capsule.layout(),
            self._inner_layout,
            self._outer_layout,
        ):
            if lay is not None:
                lay.invalidate()
                lay.activate()

        hint_h = max(120, int(self._outer_layout.totalSizeHint().height()))
        if self._max_avail_h >= 160:
            hint_h = min(hint_h, self._max_avail_h)
        self.setFixedHeight(hint_h)
