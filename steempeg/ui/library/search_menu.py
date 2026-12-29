"""Compact popup search bar anchored beneath the library Search icon button.

Supports instant plain-text search across game titles, tags, notes, and filenames
plus quiet Discord-style operators (``tag:name``, ``-tag:name``, ``has:note``,
``is:untagged``).
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.ui_density import COMFORT, UiDensity
from steempeg.ui.widgets.search_pill_button import build_search_icon

_SCOPE_NOUNS = {
    "clips": "clips",
    "rendered": "videos",
    "screenshots": "screenshots",
}
_SCOPE_PLACEHOLDERS = {
    "clips": "Search clips, tags, notes...",
    "rendered": "Search videos, tags, notes...",
    "screenshots": "Search screenshots, tags, notes...",
}
_DEFAULT_TIP = "Tip: tag:name · -tag:name · has:note"


class LibrarySearchPopup(QFrame):
    """Lightweight frameless popup holding the library search input and match counter."""

    query_changed = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("LibrarySearchPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._dense: UiDensity = COMFORT
        self._scope: str = "clips"
        self._matched: int = 0
        self._total: int = 0

        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(70)
        self._debounce.timeout.connect(self._emit_current_query)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._panel = QFrame(self)
        self._panel.setObjectName("LibrarySearchPanel")
        outer.addWidget(self._panel)

        panel_lay = QVBoxLayout(self._panel)
        panel_lay.setContentsMargins(10, 9, 10, 8)
        panel_lay.setSpacing(5)
        self._panel_lay = panel_lay

        self._input_box = QFrame(self._panel)
        self._input_box.setObjectName("LibrarySearchInputBox")
        box_lay = QHBoxLayout(self._input_box)
        box_lay.setContentsMargins(8, 2, 4, 2)
        box_lay.setSpacing(6)

        self._icon_lbl = QLabel(self._input_box)
        self._icon_lbl.setFixedSize(16, 16)
        self._icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._icon_lbl.setStyleSheet("background: transparent; border: none;")

        self.input_search = QLineEdit(self._input_box)
        self.input_search.setObjectName("LibrarySearchInput")
        self.input_search.setPlaceholderText(_SCOPE_PLACEHOLDERS["clips"])
        self.input_search.textEdited.connect(self._on_text_edited)
        self.input_search.returnPressed.connect(self._emit_immediate)

        self.btn_clear = QPushButton("×", self._input_box)
        self.btn_clear.setObjectName("LibrarySearchClearBtn")
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.btn_clear.setToolTip("Clear search")
        self.btn_clear.clicked.connect(self._on_clear_clicked)
        self.btn_clear.hide()

        box_lay.addWidget(self._icon_lbl, 0)
        box_lay.addWidget(self.input_search, 1)
        box_lay.addWidget(self.btn_clear, 0)

        self.lbl_status = QLabel(_DEFAULT_TIP, self._panel)
        self.lbl_status.setObjectName("LibrarySearchStatus")
        self.lbl_status.setStyleSheet("background: transparent; border: none;")

        panel_lay.addWidget(self._input_box)
        panel_lay.addWidget(self.lbl_status)

        self.apply_density(COMFORT)

    def apply_density(self, dense: UiDensity) -> None:
        self._dense = dense
        p = ut.active_palette()
        compact = bool(dense.compact)
        width = 272 if compact else 300
        self.setFixedWidth(width)
        self._panel_lay.setContentsMargins(
            8 if compact else 10,
            7 if compact else 9,
            8 if compact else 10,
            6 if compact else 8,
        )
        font_px = 11 if compact else 12
        status_px = 10
        clear_sz = 20 if compact else 22

        ut.set_stylesheet_if_changed(
            self._panel,
            f"""
            QFrame#LibrarySearchPanel {{
                background-color: {p.bg_card};
                border: 1px solid {p.border_card};
                border-radius: 14px;
            }}
        """,
        )
        ut.set_stylesheet_if_changed(
            self._input_box,
            f"""
            QFrame#LibrarySearchInputBox {{
                background-color: {p.bg_elevated};
                border: 1px solid {p.border_card};
                border-radius: 9px;
            }}
        """,
        )
        self._icon_lbl.setPixmap(build_search_icon(13, "#b8b8b8").pixmap(13, 13))
        ut.set_stylesheet_if_changed(
            self.input_search,
            f"""
            QLineEdit#LibrarySearchInput {{
                background: transparent;
                border: none;
                color: #efefef;
                font-family: {tok.FONT_APP};
                font-size: {font_px}px;
                font-weight: 600;
                padding: 4px 0px;
                selection-background-color: #6b5a8e;
            }}
        """,
        )
        self.btn_clear.setFixedSize(clear_sz, clear_sz)
        ut.set_stylesheet_if_changed(
            self.btn_clear,
            f"""
            QPushButton#LibrarySearchClearBtn {{
                background: transparent;
                border: none;
                border-radius: {clear_sz // 2}px;
                color: #a8a8b2;
                font-family: {tok.FONT_APP};
                font-size: {14 if not compact else 13}px;
                font-weight: bold;
                padding: 0px 0px 1px 0px;
            }}
            QPushButton#LibrarySearchClearBtn:hover {{
                background-color: {p.button_secondary_hover_bg};
                color: #ffffff;
            }}
            QPushButton#LibrarySearchClearBtn:pressed {{
                background-color: #3a324a;
                color: #ffffff;
            }}
        """,
        )
        ut.set_stylesheet_if_changed(
            self.lbl_status,
            f"""
            QLabel#LibrarySearchStatus {{
                background: transparent;
                border: none;
                color: #8e8e98;
                font-family: {tok.FONT_APP};
                font-size: {status_px}px;
                padding-left: 4px;
            }}
        """)
        self.adjustSize()

    def set_scope_state(
        self, scope: str, query: str, matched: int, total: int
    ) -> None:
        self._scope = scope if scope in _SCOPE_NOUNS else "clips"
        self.input_search.setPlaceholderText(
            _SCOPE_PLACEHOLDERS.get(self._scope, _SCOPE_PLACEHOLDERS["clips"])
        )
        clean = str(query or "")
        if self.input_search.text() != clean:
            self.input_search.blockSignals(True)
            self.input_search.setText(clean)
            self.input_search.blockSignals(False)
        self.btn_clear.setVisible(bool(clean))
        self.update_match_count(self._scope, matched, total)
        self.adjustSize()

    def update_match_count(self, scope: str, matched: int, total: int) -> None:
        self._scope = scope if scope in _SCOPE_NOUNS else self._scope
        self._matched = max(0, int(matched))
        self._total = max(0, int(total))
        query = self.input_search.text().strip()
        noun = _SCOPE_NOUNS.get(self._scope, "clips")
        if not query:
            self.lbl_status.setText(_DEFAULT_TIP)
            return
        if self._matched == 0:
            self.lbl_status.setText(f"No matching {noun}")
        else:
            self.lbl_status.setText(f"{self._matched} of {self._total} {noun}")

    def _on_text_edited(self, text: str) -> None:
        self.btn_clear.setVisible(bool(text))
        self._debounce.start()

    def _emit_immediate(self) -> None:
        self._debounce.stop()
        self._emit_current_query()

    def _emit_current_query(self) -> None:
        self.query_changed.emit(self.input_search.text())

    def _on_clear_clicked(self) -> None:
        self._debounce.stop()
        self.input_search.clear()
        self.btn_clear.hide()
        self.lbl_status.setText(_DEFAULT_TIP)
        self.query_changed.emit("")
        self.input_search.setFocus()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._debounce.isActive():
            self._debounce.stop()
            self._emit_current_query()
        super().hideEvent(event)
