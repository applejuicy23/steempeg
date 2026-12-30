"""Inline Note editor popup, Note hover preview card, and vector note badge icon."""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QGuiApplication,
    QKeyEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.library_tags import MAX_NOTE_LENGTH
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.app_events import install_app_filter, remove_app_filter
from steempeg.ui.ui_density import COMFORT, UiDensity

_BADGE_CACHE: dict[tuple[int, float, str], QPixmap] = {}
_HOVER_CARD_INSTANCE: Optional["NoteHoverCard"] = None
_MAX_HOVER_DISPLAY_CHARS = 360


def build_note_badge_pixmap(
    size_px: int = 20,
    dpr: float = 2.0,
    *,
    plate: bool = True,
) -> QPixmap:
    """Crisp vector note/document icon badge for card thumbnails (cached)."""
    size = max(12, int(size_px))
    dpr_q = round(max(1.0, float(dpr or 1.0)), 2)
    mode = "plate" if plate else "glyph"
    key = (size, dpr_q, mode)
    cached = _BADGE_CACHE.get(key)
    if cached is not None and not cached.isNull():
        return cached

    phys = max(1, int(round(size * dpr_q)))
    pix = QPixmap(phys, phys)
    pix.setDevicePixelRatio(dpr_q)
    pix.fill(Qt.GlobalColor.transparent)

    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)

    if plate:
        bg_rect = QRectF(0.5, 0.5, size - 1.0, size - 1.0)
        p.setBrush(QColor(16, 16, 20, 215))
        p.setPen(QPen(QColor(255, 255, 255, 62), 1.0))
        p.drawRoundedRect(bg_rect, 5.0, 5.0)
        pad = size * 0.21
    else:
        pad = size * 0.12

    doc_w = size - pad * 2.0
    doc_h = size - pad * 2.0
    x0 = pad + doc_w * 0.10
    y0 = pad
    rw = doc_w * 0.80
    rh = doc_h
    fold = min(rw, rh) * 0.26

    doc = QPainterPath()
    doc.moveTo(x0, y0)
    doc.lineTo(x0 + rw - fold, y0)
    doc.lineTo(x0 + rw, y0 + fold)
    doc.lineTo(x0 + rw, y0 + rh)
    doc.lineTo(x0, y0 + rh)
    doc.closeSubpath()

    stroke = max(1.05, size * 0.068)
    pen = QPen(QColor("#f0f0f5"), stroke)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawPath(doc)

    # Three tiny horizontal text lines inside the note page.
    lx0 = x0 + rw * 0.22
    lx1_full = x0 + rw * 0.78
    lx1_short = x0 + rw * 0.62
    for frac, end_x in ((0.40, lx1_full), (0.58, lx1_full), (0.76, lx1_short)):
        ly = y0 + rh * frac
        p.drawLine(lx0, ly, end_x, ly)

    p.end()
    _BADGE_CACHE[key] = pix
    return pix


class NoteHoverCard(QFrame):
    """Lightweight floating preview showing a clip's stored note without stealing focus."""

    def __init__(self) -> None:
        super().__init__(
            None,
            Qt.WindowType.ToolTip
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("NoteHoverCard")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._owner: Optional[QWidget] = None
        self._filter_installed = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._panel = QFrame(self)
        self._panel.setObjectName("NoteHoverPanel")
        outer.addWidget(self._panel)

        lay = QVBoxLayout(self._panel)
        lay.setContentsMargins(10, 7, 10, 8)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(5)

        self._hdr_icon = QLabel(self._panel)
        self._hdr_icon.setFixedSize(12, 12)
        self._hdr_icon.setPixmap(build_note_badge_pixmap(12, 2.0, plate=False))
        self._hdr_icon.setStyleSheet("background: transparent; border: none;")

        self._hdr_lbl = QLabel("Note", self._panel)
        self._hdr_lbl.setStyleSheet(
            f"color: #a8a8b5; font-family: {tok.FONT_APP}; "
            f"font-size: 10px; font-weight: 700; background: transparent; border: none;"
        )
        hdr.addWidget(self._hdr_icon, 0)
        hdr.addWidget(self._hdr_lbl, 0)
        hdr.addStretch(1)

        self._body = QLabel(self._panel)
        self._body.setWordWrap(True)
        self._body.setTextFormat(Qt.TextFormat.PlainText)
        self._body.setMaximumWidth(240)
        self._body.setStyleSheet(
            f"color: #ececec; font-family: {tok.FONT_APP}; "
            f"font-size: 11px; font-weight: 500; background: transparent; border: none;"
        )

        lay.addLayout(hdr)
        lay.addWidget(self._body)
        self._apply_theme()

    def _apply_theme(self) -> None:
        p = ut.active_palette()
        ut.set_stylesheet_if_changed(
            self._panel,
            f"""
            QFrame#NoteHoverPanel {{
                background-color: {p.tooltip_bg};
                border: 1px solid {p.border_card};
                border-radius: 10px;
            }}
        """,
        )

    def owner(self) -> Optional[QWidget]:
        return self._owner

    def present(self, owner: QWidget, text: str, anchor_global_rect: QRect) -> None:
        clean = str(text or "").strip()
        if not clean:
            self.hide()
            return
        if len(clean) > _MAX_HOVER_DISPLAY_CHARS:
            clean = clean[: _MAX_HOVER_DISPLAY_CHARS - 1].rstrip() + "…"
        self._owner = owner
        self._apply_theme()
        self._body.setText(clean)
        self._panel.adjustSize()
        self.adjustSize()

        gap = 6
        w = self.width()
        h = self.height()
        x = anchor_global_rect.left()
        y = anchor_global_rect.top() - h - gap

        screen = QGuiApplication.screenAt(anchor_global_rect.center())
        if screen is None:
            screen = QGuiApplication.primaryScreen()
        if screen is not None:
            avail = screen.availableGeometry()
            if y < avail.top() + 4:
                y = anchor_global_rect.bottom() + gap
            if x + w > avail.right() - 4:
                x = avail.right() - w - 4
            if x < avail.left() + 4:
                x = avail.left() + 4
            if y + h > avail.bottom() - 4:
                y = max(avail.top() + 4, avail.bottom() - h - 4)

        self.move(QPoint(int(x), int(y)))
        if not self.isVisible():
            self.show()
        self.raise_()
        self._ensure_app_filter(True)

    def _ensure_app_filter(self, want: bool) -> None:
        app = QApplication.instance()
        if app is None:
            return
        if want and not self._filter_installed:
            install_app_filter(
                app,
                self,
                QEvent.Type.Wheel,
                QEvent.Type.MouseButtonPress,
                QEvent.Type.KeyPress,
                QEvent.Type.WindowDeactivate,
                QEvent.Type.ApplicationDeactivate,
            )
            self._filter_installed = True
        elif not want and self._filter_installed:
            remove_app_filter(app, self)
            self._filter_installed = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if self.isVisible() and event.type() in (
            QEvent.Type.Wheel,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.KeyPress,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.ApplicationDeactivate,
        ):
            self.hide()
        return False

    def hideEvent(self, event) -> None:  # noqa: N802
        self._ensure_app_filter(False)
        self._owner = None
        super().hideEvent(event)


def _get_hover_card() -> NoteHoverCard:
    global _HOVER_CARD_INSTANCE
    if _HOVER_CARD_INSTANCE is None:
        _HOVER_CARD_INSTANCE = NoteHoverCard()
    return _HOVER_CARD_INSTANCE


def show_note_hover_card(
    owner: QWidget,
    text: str,
    anchor_global_rect: Optional[QRect] = None,
) -> None:
    """Display the themed note hover card anchored near ``owner``."""
    clean = str(text or "").strip()
    if not clean:
        hide_note_hover_card(owner)
        return
    if anchor_global_rect is None:
        top_left = owner.mapToGlobal(QPoint(0, 0))
        anchor_global_rect = QRect(top_left, owner.size())
    card = _get_hover_card()
    card.present(owner, clean, anchor_global_rect)


def hide_note_hover_card(owner: Optional[QWidget] = None) -> None:
    """Hide the floating note hover card (scoped to ``owner`` when provided)."""
    card = _HOVER_CARD_INSTANCE
    if card is None or not card.isVisible():
        return
    if owner is None or card.owner() is owner:
        card.hide()


class NoteEditorPopup(QFrame):
    """Inline popup editor for adding, editing, or clearing a clip's note."""

    note_saved = Signal(str)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("NoteEditorPopup")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._dense: UiDensity = COMFORT
        self._initial_note: str = ""
        self._had_note: bool = False

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        self._panel = QFrame(self)
        self._panel.setObjectName("NoteEditorPanel")
        outer.addWidget(self._panel)

        lay = QVBoxLayout(self._panel)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        self._lay = lay

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)

        self._icon_lbl = QLabel(self._panel)
        self._icon_lbl.setFixedSize(14, 14)
        self._icon_lbl.setPixmap(build_note_badge_pixmap(14, 2.0, plate=False))
        self._icon_lbl.setStyleSheet("background: transparent; border: none;")

        self.lbl_title = QLabel("Note", self._panel)
        self.lbl_title.setStyleSheet("background: transparent; border: none;")

        self.lbl_subtitle = QLabel("", self._panel)
        self.lbl_subtitle.setStyleSheet("background: transparent; border: none;")

        hdr.addWidget(self._icon_lbl, 0)
        hdr.addWidget(self.lbl_title, 0)
        hdr.addWidget(self.lbl_subtitle, 1)

        self.editor = QPlainTextEdit(self._panel)
        self.editor.setObjectName("NoteEditorInput")
        self.editor.setPlaceholderText("Write a note...")
        self.editor.setFixedHeight(84)
        self.editor.textChanged.connect(self._on_text_changed)
        self.editor.installEventFilter(self)

        meta_row = QHBoxLayout()
        meta_row.setContentsMargins(0, 0, 0, 0)
        meta_row.setSpacing(6)
        self.lbl_chars = QLabel(f"0 / {MAX_NOTE_LENGTH}", self._panel)
        self.lbl_chars.setStyleSheet("background: transparent; border: none;")
        meta_row.addStretch(1)
        meta_row.addWidget(self.lbl_chars, 0)

        btn_row = QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(6)

        self.btn_clear = QPushButton("Clear", self._panel)
        self.btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_clear.clicked.connect(self._on_clear_clicked)
        self.btn_clear.hide()

        self.btn_cancel = QPushButton("Cancel", self._panel)
        self.btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_cancel.clicked.connect(self.close)

        self.btn_save = QPushButton("Save", self._panel)
        self.btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_save.clicked.connect(self._on_save_clicked)

        btn_row.addWidget(self.btn_clear, 0)
        btn_row.addStretch(1)
        btn_row.addWidget(self.btn_cancel, 0)
        btn_row.addWidget(self.btn_save, 0)

        lay.addLayout(hdr)
        lay.addWidget(self.editor)
        lay.addLayout(meta_row)
        lay.addLayout(btn_row)

        self.apply_density(COMFORT)

    def apply_density(self, dense: UiDensity) -> None:
        self._dense = dense
        p = ut.active_palette()
        compact = bool(dense.compact)
        self.setFixedWidth(288 if compact else 320)
        self._lay.setContentsMargins(
            10 if compact else 12,
            8 if compact else 10,
            10 if compact else 12,
            8 if compact else 10,
        )
        ut.set_stylesheet_if_changed(
            self._panel,
            f"""
            QFrame#NoteEditorPanel {{
                background-color: {p.bg_card};
                border: 1px solid {p.border_card};
                border-radius: 14px;
            }}
        """,
        )
        ut.set_stylesheet_if_changed(
            self.lbl_title,
            f"color: #efefef; font-family: {tok.FONT_APP}; "
            f"font-size: {12 if compact else 13}px; font-weight: 700; "
            f"background: transparent; border: none;",
        )
        ut.set_stylesheet_if_changed(
            self.lbl_subtitle,
            f"color: #8f8f9c; font-family: {tok.FONT_APP}; "
            f"font-size: {10 if compact else 11}px; "
            f"background: transparent; border: none;",
        )
        ut.set_stylesheet_if_changed(
            self.editor,
            f"""
            QPlainTextEdit#NoteEditorInput {{
                background-color: {p.bg_elevated};
                color: #ececec;
                border: 1px solid {p.border_card};
                border-radius: 9px;
                font-family: {tok.FONT_APP};
                font-size: {11 if compact else 12}px;
                padding: 6px 8px;
                selection-background-color: #6b5a8e;
            }}
            QPlainTextEdit#NoteEditorInput:focus {{
                border: 1px solid #b29ae7;
            }}
        """,
        )
        ut.set_stylesheet_if_changed(
            self.lbl_chars,
            f"color: #848490; font-family: {tok.FONT_APP}; font-size: 10px; "
            f"background: transparent; border: none;",
        )
        sec_style = f"""
            QPushButton {{
                background-color: {p.button_secondary_bg};
                border: 1px solid {p.button_secondary_border};
                border-radius: 8px;
                color: #e4e4e4;
                font-family: {tok.FONT_APP};
                font-size: {11 if compact else 12}px;
                font-weight: 600;
                padding: {4 if compact else 5}px {10 if compact else 12}px;
            }}
            QPushButton:hover {{
                background-color: {p.button_secondary_hover_bg};
                border-color: #6b5a8e;
            }}
            QPushButton:pressed {{
                background-color: {p.button_secondary_pressed_bg};
                border-color: #b29ae7;
            }}
        """
        clear_style = f"""
            QPushButton {{
                background-color: transparent;
                border: 1px solid {p.border_card};
                border-radius: 8px;
                color: #d98989;
                font-family: {tok.FONT_APP};
                font-size: {11 if compact else 12}px;
                font-weight: 600;
                padding: {4 if compact else 5}px {9 if compact else 10}px;
            }}
            QPushButton:hover {{
                background-color: rgba(240, 101, 101, 0.14);
                border-color: #c86464;
                color: #ffb3b3;
            }}
        """
        ut.set_stylesheet_if_changed(self.btn_cancel, sec_style)
        ut.set_stylesheet_if_changed(self.btn_clear, clear_style)
        ut.set_stylesheet_if_changed(
            self.btn_save,
            ut.tags_add_button_stylesheet(
                font=11 if compact else 12,
                pad_v=4 if compact else 5,
                pad_h=10 if compact else 12,
                min_h=20 if compact else 24,
                radius=8,
                border=1 if compact else 2,
            ),
        )
        self.adjustSize()

    def open_for(
        self, title: str, initial_note: str, *, item_count: int = 1
    ) -> None:
        self._initial_note = str(initial_note or "").replace("\r\n", "\n").replace("\r", "\n").strip()
        self._had_note = bool(self._initial_note)
        self.lbl_title.setText("Note" if item_count <= 1 else f"Note ({item_count} items)")
        clean_title = str(title or "").strip()
        fm = QFontMetrics(self.lbl_subtitle.font())
        elided = fm.elidedText(clean_title, Qt.TextElideMode.ElideRight, 175)
        self.lbl_subtitle.setText(elided)
        self.lbl_subtitle.setToolTip(clean_title)
        self.lbl_subtitle.setVisible(bool(clean_title))

        self.editor.blockSignals(True)
        self.editor.setPlainText(self._initial_note)
        self.editor.blockSignals(False)
        cursor = self.editor.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        self.editor.setTextCursor(cursor)
        self.btn_clear.setVisible(self._had_note)
        self._sync_save_state()
        self.adjustSize()

    def _on_text_changed(self) -> None:
        text = self.editor.toPlainText()
        if len(text) > MAX_NOTE_LENGTH:
            pos = self.editor.textCursor().position()
            self.editor.blockSignals(True)
            self.editor.setPlainText(text[:MAX_NOTE_LENGTH])
            cur = self.editor.textCursor()
            cur.setPosition(min(pos, MAX_NOTE_LENGTH))
            self.editor.setTextCursor(cur)
            self.editor.blockSignals(False)
        self._sync_save_state()

    def _sync_save_state(self) -> None:
        raw = self.editor.toPlainText()
        norm = raw.replace("\r\n", "\n").replace("\r", "\n").strip()
        self.lbl_chars.setText(f"{len(raw)} / {MAX_NOTE_LENGTH}")
        changed = norm != self._initial_note
        can_save = changed and (bool(norm) or self._had_note)
        self.btn_save.setEnabled(can_save)

    def _on_save_clicked(self) -> None:
        text = self.editor.toPlainText().replace("\r\n", "\n").replace("\r", "\n").strip()
        self.note_saved.emit(text)
        self.close()

    def _on_clear_clicked(self) -> None:
        self.note_saved.emit("")
        self.close()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.editor and event.type() == QEvent.Type.KeyPress:
            mods = event.modifiers()
            key = event.key()
            if (
                key in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and bool(mods & Qt.KeyboardModifier.ControlModifier)
            ):
                if self.btn_save.isEnabled():
                    self._on_save_clicked()
                return True
            if key == Qt.Key.Key_Escape:
                self.close()
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            event.accept()
            return
        super().keyPressEvent(event)
