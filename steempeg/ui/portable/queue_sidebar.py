"""Render-queue sidebar for the portable Render sheet — desktop-style cards with thumbs."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal, QSize, QTimer
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steempeg.infra.paths import get_resource_path, get_save_directory, reveal_in_file_manager
from steempeg.ui.pro_appearance import render_status_color
from steempeg.render.queue import JobStatus, RenderJob
from steempeg.render.queue_display import (
    format_job_datetime_line,
    format_job_output,
    format_job_preset,
    format_job_trim,
)
from steempeg.ui import design_tokens as tok
from steempeg.ui.queue_card_shared import (
    STATUS_BORDER_IDLE,
    _FONT,
    queue_menu_stylesheet,
    build_queue_thumb_strip,
    job_can_remove,
    queue_card_idle_border,
    set_game_icon_label,
    status_border_for_job,
    status_dot_style,
)
from steempeg.ui.library.library_styles import (
    LIBRARY_SCROLLBAR_VERTICAL,
    install_library_vertical_scrollbar,
)
from steempeg.ui import ui_theme as ut
from steempeg.ui.ui_density import COMFORT
from steempeg.ui.widgets.elided_label import ElidedLabel
from steempeg.ui.widgets.steempeg_check import SteempegCheckBox
from steempeg.ui.widgets.thumb_loading_overlay import ThumbLoadingOverlay

# Fallback rails when geometry helper is unavailable; live width comes from sheets.
# 390 = Deck / 1280×800 rail (golden + a little text room).
_SIDEBAR_W_COMPACT = 390
_SIDEBAR_W_SPACIOUS = 400
_THUMB_W = 120
_THUMB_H = 72
_TITLE_ICON = 22
_QUEUE_ICON = 18
_REMOVE_SIZE = 26
_REMOVE_INSET = 8  # breathing room from the card corner
# Title-only gutter so the overlaid ✕ doesn't sit on the game name.
# Meta / preset / path use the full text column (no dead air under the X).
_REMOVE_TEXT_PAD = _REMOVE_SIZE + _REMOVE_INSET
# Same typeface as desktop Refresh / Choose Folder (Segoe UI bold + footer_font).
_HEADER_FONT = int(COMFORT.footer_font)
_HEADER_RADIUS = int(COMFORT.footer_radius)
_HEADER_MIN_H = int(COMFORT.footer_min_h)
_HEADER_ICON = 16
# ~28px chip — matches pre–TrueDark portable header + footer family.
_HEADER_CHIP_H = max(28, int(_HEADER_MIN_H) + 4)
_HEADER_ACTIONS_SP = 4  # History | Clear | Add cluster (tighter than title gap)

# Hidden sink so discarded queue rows never become top-level X11 windows.
_DISPOSE_SINK: QWidget | None = None


def _dispose_sink() -> QWidget:
    global _DISPOSE_SINK
    if _DISPOSE_SINK is None:
        sink = QWidget()
        sink.setObjectName("portableQueueDisposeSink")
        sink.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        sink.hide()
        _DISPOSE_SINK = sink
    return _DISPOSE_SINK


def _scroll_child_visible(w: QWidget) -> None:
    parent = w.parentWidget()
    while parent is not None:
        if isinstance(parent, QScrollArea):
            parent.ensureWidgetVisible(w, 24, 24)
            return
        parent = parent.parentWidget()


def _dispose_list_child(w: QWidget) -> None:
    """Detach a list row without mapping a top-level window (Linux X11 flash/hang)."""
    try:
        w.hide()
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        # Never setParent(None) on xcb — that promotes the card to a real window
        # (compressed Muse Dash block floating alone) and can freeze the app.
        w.setParent(_dispose_sink())
    except RuntimeError:
        return
    w.deleteLater()


_TOGGLE_SELECT_MODIFIERS = Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier
_MULTI_SELECT_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.ShiftModifier
    | Qt.KeyboardModifier.AltModifier
)

# Status outline only (no card fill by status) — pipeline colours live in
# queue_card_shared.status_border_for_job.

_REMOVE_BTN_STYLE = """
QPushButton#portableQueueRemoveBtn {
    background-color: rgba(120, 45, 45, 0.92);
    border: 1px solid #aa4444;
    color: #ffcccc;
    font-size: 13px;
    font-weight: bold;
    border-radius: 13px;
    padding: 0;
}
QPushButton#portableQueueRemoveBtn:hover {
    background-color: #cc3333;
    color: #ffffff;
    border: 1px solid #ff6666;
}
"""

_EMPTY_TITLE = "Here is empty!"
# Explicit <br> (not word-wrap) so Qt doesn't squash the hint under layout pressure.
_EMPTY_HINT = "Add current clip.<br>or queue from"


def _queue_header_btn_styles() -> tuple[str, str, str, int]:
    """History icon, Clear label, Add label — theme-aware secondary family."""
    chip_h = _HEADER_CHIP_H
    hist = ut.toolbar_icon_button_stylesheet(radius=8, height=chip_h)
    # Clear carries a 16px icon — pad to icon height, not font, inside fixed chip_h.
    clear_pad_v = max(2, (chip_h - _HEADER_ICON - 4) // 2)
    clear = ut.dash_secondary_button_stylesheet(
        font=_HEADER_FONT,
        radius=8,
        pad=f"{clear_pad_v}px 10px {clear_pad_v}px 8px",
    )
    add = ut.toolbar_text_button_stylesheet(
        radius=_HEADER_RADIUS, font_px=_HEADER_FONT, height=chip_h
    )
    return hist, clear, add, chip_h


def _pin_queue_header_buttons(
    sidebar: "PortableQueueSidebar",
    *,
    btn_hist: str,
    btn_clear: str,
    btn_add: str,
    chip_h: int,
) -> None:
    """Lock History / Clear / Add to chip height — layout cannot squash them."""
    header = sidebar.findChild(QFrame, "portableQueueHeader")
    if header is not None:
        head_lay = header.layout()
        if head_lay is not None:
            head_lay.setSpacing(6)
        header.setMinimumHeight(chip_h + 20)  # head_lay top/bottom margins (10+10)
    if hasattr(sidebar, "_btn_history"):
        sidebar._btn_history.setStyleSheet(btn_hist)
        sidebar._btn_history.setFixedSize(chip_h, chip_h)
        sidebar._btn_history.setMinimumSize(chip_h, chip_h)
        sidebar._btn_history.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        sidebar._btn_history.setIconSize(QSize(_HEADER_ICON, _HEADER_ICON))
    if hasattr(sidebar, "_btn_clear"):
        sidebar._btn_clear.setStyleSheet(btn_clear)
        sidebar._btn_clear.setFixedHeight(chip_h)
        sidebar._btn_clear.setMinimumHeight(chip_h)
        sidebar._btn_clear.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        sidebar._btn_clear.setIconSize(QSize(_HEADER_ICON, _HEADER_ICON))
    if hasattr(sidebar, "_btn_add"):
        sidebar._btn_add.setStyleSheet(btn_add)
        sidebar._btn_add.setFixedHeight(chip_h)
        sidebar._btn_add.setMinimumHeight(chip_h)
        sidebar._btn_add.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )


def _queue_cache_dir(app) -> str:
    return getattr(app, "cache_dir", None) or os.path.join(get_save_directory(), "cache")


def _row_stylesheet(*, selected: bool, border: str, border_w: int) -> str:
    idle = queue_card_idle_border()
    return ut.portable_queue_row_stylesheet(
        selected=selected,
        border=border,
        border_w=border_w,
        idle_border=idle,
    )


class _PortableQueueRow(QFrame):
    """Queue card: activate on LMB, Alt/Ctrl toggle, Shift range, ✕ + context menu."""

    clicked = Signal(str, object)  # job_id, keyboard modifiers
    go_to_clip_requested = Signal(str)
    remove_requested = Signal(str)

    def __init__(
        self,
        job: RenderJob,
        index: int,
        selected: bool,
        *,
        border_color: str = STATUS_BORDER_IDLE,
        border_w: int = 1,
        cache_dir: str | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("portableQueueRow")
        self._job = job
        self._job_id = job.id
        self._selected = selected
        self._border_color = border_color
        self._border_w = border_w
        self._press_on_remove = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._apply_chrome()

        lay = QHBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)
        lay.setSpacing(8)

        thumb_wrap, badge, _ = build_queue_thumb_strip(
            job,
            width=_THUMB_W,
            height=_THUMB_H,
            show_game_icon=False,
            cache_dir=cache_dir,
        )
        badge.setText(str(index))
        self._index_badge = badge
        thumb_wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(thumb_wrap, 0, Qt.AlignmentFlag.AlignTop)
        self._thumb_wrap = thumb_wrap
        self._loading = False
        self._load_overlay = ThumbLoadingOverlay(thumb_wrap, radius=12.0, pen_w=3)
        self._load_overlay.setGeometry(0, 0, _THUMB_W, _THUMB_H)
        self._load_overlay.hide()

        text = QVBoxLayout()
        text.setSpacing(3)
        text.setContentsMargins(0, 0, 0, 0)

        title_row = QHBoxLayout()
        # Reserve corner only for the title — lower lines can use full width.
        title_row.setContentsMargins(
            0, 0, _REMOVE_TEXT_PAD if job_can_remove(job) else 0, 0
        )
        title_row.setSpacing(8)

        icon = QLabel()
        set_game_icon_label(icon, job, size=_TITLE_ICON)
        title_row.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)

        title = ElidedLabel(job.game_name.strip() or os.path.basename(job.clip_path))
        title.setStyleSheet(f"color: #f0f0f0; font-size: 13px; font-weight: bold; {_FONT}")
        title.setMinimumWidth(0)
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        title_row.addWidget(title, 1)
        text.addLayout(title_row)

        meta = ElidedLabel(format_job_datetime_line(job))
        meta.setStyleSheet(f"color: #888888; font-size: 11px; {_FONT}")
        meta.setMinimumWidth(0)
        text.addWidget(meta)

        preset = ElidedLabel(format_job_preset(job.settings))
        preset.setStyleSheet(f"color: #c4b5e8; font-size: 11px; {_FONT}")
        preset.setMinimumWidth(0)
        text.addWidget(preset)

        trim_text = format_job_trim(job.settings)
        has_trim = (
            job.settings.is_trim_mode
            and job.settings.trim_end_ms > job.settings.trim_start_ms
        )
        if has_trim and trim_text:
            trim_lbl = ElidedLabel(trim_text)
            trim_lbl.setStyleSheet(f"color: #b29ae7; font-size: 11px; {_FONT}")
            trim_lbl.setMinimumWidth(0)
            text.addWidget(trim_lbl)

        out_line = ElidedLabel(format_job_output(job))
        out_line.setStyleSheet(f"color: #999999; font-size: 11px; {_FONT}")
        out_line.setMinimumWidth(0)
        text.addWidget(out_line)

        lay.addLayout(text, 1)

        # Overlay ✕ on the card corner — visible only while the cursor is over the card.
        self._btn_remove = None
        if job_can_remove(job):
            self._btn_remove = QPushButton("✕", self)
            self._btn_remove.setObjectName("portableQueueRemoveBtn")
            self._btn_remove.setFixedSize(_REMOVE_SIZE, _REMOVE_SIZE)
            self._btn_remove.setToolTip("Remove from queue")
            self._btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
            self._btn_remove.setStyleSheet(_REMOVE_BTN_STYLE)
            self._btn_remove.clicked.connect(
                lambda: self.remove_requested.emit(self._job_id)
            )
            self._btn_remove.hide()
            self._btn_remove.raise_()

        for label in self.findChildren(QLabel):
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumHeight(max(_THUMB_H + 12, 96))
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        hint = super().sizeHint()
        h = max(int(hint.height()), int(self.minimumHeight()), _THUMB_H + 12, 96)
        return QSize(max(int(hint.width()), 1), h)

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt override
        # Match scroll-host pattern: never report a compressed min under layout pressure.
        return self.sizeHint()

    def enterEvent(self, event):
        if self._btn_remove is not None:
            self._btn_remove.show()
            self._place_remove_btn()
            self._btn_remove.raise_()
        super().enterEvent(event)

    def leaveEvent(self, event):
        if self._btn_remove is not None:
            self._btn_remove.hide()
        super().leaveEvent(event)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_remove_btn()

    def showEvent(self, event):
        super().showEvent(event)
        self._place_remove_btn()

    def _place_remove_btn(self) -> None:
        btn = self._btn_remove
        if btn is None:
            return
        btn.move(
            max(0, self.width() - btn.width() - _REMOVE_INSET),
            _REMOVE_INSET,
        )
        btn.raise_()

    def set_index(self, index: int, *, color: str | None = None) -> None:
        badge = getattr(self, "_index_badge", None)
        if badge is None:
            return
        badge.setText(str(index))
        if color:
            badge.setStyleSheet(status_dot_style(color))

    def set_selected(self, selected: bool) -> None:
        self._selected = bool(selected)
        self._apply_chrome()

    def set_loading(self, loading: bool, *, percent: int | None = None) -> None:
        self._loading = bool(loading)
        overlay = getattr(self, "_load_overlay", None)
        wrap = getattr(self, "_thumb_wrap", None)
        if overlay is None or wrap is None:
            return
        if self._loading:
            overlay.setGeometry(0, 0, wrap.width() or _THUMB_W, wrap.height() or _THUMB_H)
            overlay.set_clip_radii(8.0, 8.0, 8.0, 8.0)
            overlay.start(percent=0 if percent is None else percent)
            overlay.raise_()
        else:
            overlay.stop()

    def set_loading_progress(self, percent: int | None) -> None:
        overlay = getattr(self, "_load_overlay", None)
        if overlay is None or not getattr(self, "_loading", False):
            return
        overlay.set_progress(percent)
        overlay.repaint()

    def is_loading(self) -> bool:
        return bool(getattr(self, "_loading", False))

    def set_status_border(self, border_color: str, border_w: int = 2) -> None:
        self._border_color = border_color
        self._border_w = int(border_w)
        self._apply_chrome()

    def _apply_chrome(self) -> None:
        self.setStyleSheet(
            _row_stylesheet(
                selected=self._selected,
                border=self._border_color,
                border_w=self._border_w,
            )
        )

    def _hit_remove_button(self, event) -> bool:
        if self._btn_remove is None or not self._btn_remove.isVisible():
            return False
        gp = event.globalPosition().toPoint()
        return self._btn_remove.rect().contains(self._btn_remove.mapFromGlobal(gp))

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._hit_remove_button(event):
            self._press_on_remove = True
            event.accept()
            return
        self._press_on_remove = False
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._job_id, event.modifiers())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._press_on_remove:
            self._press_on_remove = False
            if (
                event.button() == Qt.MouseButton.LeftButton
                and self._hit_remove_button(event)
            ):
                self.remove_requested.emit(self._job_id)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet(queue_menu_stylesheet())
        job = self._job

        act_select = menu.addAction("▶️  Select in editor")
        act_select.triggered.connect(
            lambda: self.clicked.emit(self._job_id, Qt.KeyboardModifier.NoModifier)
        )

        is_file_src = bool(job.clip_path) and os.path.isfile(job.clip_path)
        act_goto = menu.addAction("🔍  Go to File" if is_file_src else "🔍  Go to Clip")
        act_goto.setEnabled(bool(job.clip_path))
        act_goto.triggered.connect(lambda: self.go_to_clip_requested.emit(self._job_id))

        from steempeg.ui.queue_preset_menu import add_export_preset_menu_actions

        add_export_preset_menu_actions(menu, self, self._job_id)

        act_open_clip = menu.addAction("📂  Open clip folder")
        clip_exists = bool(job.clip_path) and (
            os.path.isdir(job.clip_path) or os.path.isfile(job.clip_path)
        )
        act_open_clip.setEnabled(clip_exists)
        if clip_exists:
            act_open_clip.triggered.connect(
                lambda: reveal_in_file_manager(job.clip_path)
            )

        if job_can_remove(job):
            menu.addSeparator()
            act_remove = menu.addAction("🗑️  Remove from queue")
            act_remove.triggered.connect(
                lambda: self.remove_requested.emit(self._job_id)
            )

        menu.exec(event.globalPos())


class _PortableQueueHost(QWidget):
    """Scroll body: min height = preferred height so list rows are not squashed."""

    def sizeHint(self) -> QSize:  # noqa: N802 — Qt override
        lay = self.layout()
        if lay is None:
            return super().sizeHint()
        hint = lay.sizeHint()
        margins = lay.contentsMargins()
        total_h = margins.top() + margins.bottom()
        visible = 0
        for i in range(lay.count()):
            item = lay.itemAt(i)
            if item is None:
                continue
            child = item.widget()
            if child is None or not child.isVisibleTo(self):
                continue
            total_h += max(int(child.minimumHeight()), int(child.sizeHint().height()))
            visible += 1
        if visible > 1:
            total_h += int(lay.spacing()) * (visible - 1)
        return QSize(max(int(hint.width()), 1), max(int(hint.height()), total_h, 1))

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt override
        return self.sizeHint()


class PortableQueueSidebar(QWidget):
    """Left queue rail: rounded header (title + Add) above a separate clips list panel."""

    job_selected = Signal(str)
    go_to_clip_requested = Signal(str)

    def __init__(self, app, parent: QWidget | None = None, *, compact: bool = True):
        super().__init__(parent)
        self._app = app
        self._selected_ids: set[str] = set()
        self._anchor_id: str | None = None
        self._row_ids: list[str] = []
        self._rows: dict[str, _PortableQueueRow] = {}
        dismissed = False
        if hasattr(app, "load_user_settings"):
            try:
                # Portable has its own dismiss flag — desktop "Don't show again"
                # must not hide this sheet stub.
                dismissed = bool(
                    app.load_user_settings().get(
                        "portable_queue_empty_hint_dismissed", False
                    )
                )
            except Exception:
                dismissed = False
        self._empty_hint_dismissed = dismissed
        self._compact = bool(compact)
        rail_w = _SIDEBAR_W_COMPACT if self._compact else _SIDEBAR_W_SPACIOUS
        self.setFixedWidth(rail_w)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Expanding)
        self.apply_ui_theme_chrome()

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(10)

        # --- Header panel: icon + Queue title + Add + ---
        header = QFrame()
        header.setObjectName("portableQueueHeader")
        header.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        head_lay = QHBoxLayout(header)
        head_lay.setContentsMargins(12, 10, 12, 10)
        head_lay.setSpacing(6)

        self._title_icon = QLabel()
        self._title_icon.setFixedSize(_QUEUE_ICON, _QUEUE_ICON)
        self._title_icon.setStyleSheet("background: transparent; border: none;")
        queue_icon_path = get_resource_path("queue.png")
        if queue_icon_path and os.path.isfile(queue_icon_path):
            self._title_icon.setPixmap(
                QPixmap(queue_icon_path).scaled(
                    _QUEUE_ICON,
                    _QUEUE_ICON,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        head_lay.addWidget(self._title_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        self._title = QLabel("Queue")
        self._title.setStyleSheet(
            f"color: #ffffff; font-family: {tok.FONT_APP}; font-size: {_HEADER_FONT}px; "
            f"font-weight: bold; background: transparent;"
        )
        head_lay.addWidget(self._title, 1, Qt.AlignmentFlag.AlignVCenter)

        # History + Clear + Add — tighter cluster (desktop queue toolbar family).
        actions = QWidget()
        actions.setObjectName("portableQueueHeaderActions")
        actions.setStyleSheet("background: transparent;")
        actions_lay = QHBoxLayout(actions)
        actions_lay.setContentsMargins(0, 0, 0, 0)
        actions_lay.setSpacing(_HEADER_ACTIONS_SP)

        btn_hist, btn_clear, btn_add, chip_h = _queue_header_btn_styles()
        self._btn_history = QPushButton()
        self._btn_history.setObjectName("portableQueueHistory")
        self._btn_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_history.setToolTip("Render History — past batches and exports")
        hist_icon = get_resource_path("history.png")
        if hist_icon and os.path.isfile(hist_icon):
            self._btn_history.setIcon(QIcon(hist_icon))
        else:
            self._btn_history.setText("⏱")
        self._btn_history.clicked.connect(self._on_history)
        actions_lay.addWidget(self._btn_history, 0, Qt.AlignmentFlag.AlignVCenter)

        self._btn_clear = QPushButton(" Clear")
        self._btn_clear.setObjectName("portableQueueClear")
        self._btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear.setToolTip("Clear the render queue")
        clear_icon = get_resource_path("clear.png")
        if clear_icon and os.path.isfile(clear_icon):
            self._btn_clear.setIcon(QIcon(clear_icon))
        self._btn_clear.clicked.connect(self._on_clear)
        actions_lay.addWidget(self._btn_clear, 0, Qt.AlignmentFlag.AlignVCenter)

        # Heavy plus (U+FF0B fullwidth) reads bolder than ASCII "+" at the same px size.
        self._btn_add = QPushButton("Add ＋")
        self._btn_add.setObjectName("portableQueueAdd")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_add.setToolTip("Add the current clip to the queue")
        self._btn_add.clicked.connect(self._on_add_current)
        actions_lay.addWidget(self._btn_add, 0, Qt.AlignmentFlag.AlignVCenter)

        _pin_queue_header_buttons(
            self, btn_hist=btn_hist, btn_clear=btn_clear, btn_add=btn_add, chip_h=chip_h
        )
        head_lay.addWidget(actions, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addWidget(header, 0)

        # --- List panel: clip cards only ---
        list_panel = QFrame()
        list_panel.setObjectName("portableQueueList")
        list_panel.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        list_lay = QVBoxLayout(list_panel)
        # Slightly tighter sides so elided meta/path get a few more px.
        list_lay.setContentsMargins(6, 8, 6, 8)
        list_lay.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea { background: transparent; border: none; }"
            + LIBRARY_SCROLLBAR_VERTICAL
        )
        install_library_vertical_scrollbar(scroll)
        self._scroll = scroll

        self._host = _PortableQueueHost()
        self._host.setStyleSheet("background: transparent;")
        self._host.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum
        )
        self._list = QVBoxLayout(self._host)
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(8)
        self._list.addStretch(1)

        self._empty_center = self._build_empty_stub()
        self._list.insertWidget(0, self._empty_center)

        scroll.setWidget(self._host)
        list_lay.addWidget(scroll, 1)
        root.addWidget(list_panel, 1)
        self.refresh()

    def _build_empty_stub(self) -> QWidget:
        """Desktop Render Queue empty panel chrome, portable hint text."""
        center = QWidget()
        center.setObjectName("portableQueueEmptyCenter")
        center.setStyleSheet("background: transparent;")
        center.setMinimumHeight(200)
        lay = QVBoxLayout(center)
        lay.setContentsMargins(12, 24, 12, 24)
        lay.setSpacing(0)

        panel = QFrame()
        panel.setObjectName("portableQueueEmptyPanel")
        panel.setStyleSheet(ut.portable_queue_empty_panel_stylesheet())
        panel.setMaximumWidth(280)
        panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
        panel_lay = QVBoxLayout(panel)
        panel_lay.setContentsMargins(16, 16, 16, 14)
        panel_lay.setSpacing(8)
        panel_lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        title = QLabel(_EMPTY_TITLE)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setWordWrap(False)
        title.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        title.setStyleSheet(
            f"color: #c4b5e8; font-size: 14px; font-weight: bold; border: none;"
            f" background: transparent; {_FONT}"
        )
        hint = QLabel(_EMPTY_HINT)
        hint.setTextFormat(Qt.TextFormat.RichText)
        hint.setWordWrap(False)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        hint.setStyleSheet(
            f"color: #8a8a8a; font-size: 12px; border: none; background: transparent; {_FONT}"
        )
        dismiss = SteempegCheckBox("Don't show again")
        dismiss.setChecked(self._empty_hint_dismissed)
        dismiss.toggled.connect(self._on_empty_hint_dismiss_toggled)

        panel_lay.addWidget(title)
        panel_lay.addWidget(hint)
        panel_lay.addSpacing(8)
        panel_lay.addWidget(dismiss, 0, Qt.AlignmentFlag.AlignCenter)

        lay.addStretch(1)
        lay.addWidget(panel, 0, Qt.AlignmentFlag.AlignHCenter)
        lay.addStretch(2)
        return center

    def _on_empty_hint_dismiss_toggled(self, checked: bool) -> None:
        self._empty_hint_dismissed = bool(checked)
        if hasattr(self._app, "save_user_settings"):
            self._app.save_user_settings(
                "portable_queue_empty_hint_dismissed", self._empty_hint_dismissed
            )
        jobs = self._jobs_snapshot()
        self._sync_empty_visibility(jobs)
        self._relayout_scroll_body()

    def apply_rail_width(
        self, *, compact: bool | None = None, width: int | None = None
    ) -> None:
        """Set Queue rail width from sheet geometry (or compact/spacious fallback)."""
        if compact is not None:
            self._compact = bool(compact)
        if width is not None and int(width) > 0:
            want = int(width)
        else:
            want = _SIDEBAR_W_COMPACT if self._compact else _SIDEBAR_W_SPACIOUS
        if self.minimumWidth() == want and self.maximumWidth() == want:
            return
        self.setFixedWidth(want)

    def apply_ui_theme_chrome(self) -> None:
        """Default mid-gray Queue rail → TrueDark elevated tokens + buttons/cards."""
        self.setStyleSheet(ut.portable_queue_panel_stylesheet())
        btn_hist, btn_clear, btn_add, chip_h = _queue_header_btn_styles()
        _pin_queue_header_buttons(
            self, btn_hist=btn_hist, btn_clear=btn_clear, btn_add=btn_add, chip_h=chip_h
        )
        empty = getattr(self, "_empty_center", None)
        if empty is not None:
            panel = empty.findChild(QFrame, "portableQueueEmptyPanel")
            if panel is not None:
                panel.setStyleSheet(ut.portable_queue_empty_panel_stylesheet())
        jobs = self._jobs_snapshot()
        if jobs:
            self._sync_row_chrome(jobs)

    def _jobs_snapshot(self) -> list[RenderJob]:
        return list(getattr(getattr(self._app, "render_queue", None), "jobs", []) or [])

    def _sync_title(self, jobs: list[RenderJob]) -> None:
        pending = sum(
            1
            for j in jobs
            if getattr(j, "status", None) in (JobStatus.QUEUED, JobStatus.RENDERING)
        )
        self._title.setText(f"Queue ({pending})" if pending else f"Queue ({len(jobs)})")
        if hasattr(self, "_btn_clear"):
            self._btn_clear.setEnabled(len(jobs) > 0)

    def _sync_selection_ids(self, jobs: list[RenderJob]) -> None:
        live_ids = {j.id for j in jobs}
        self._selected_ids = {jid for jid in self._selected_ids if jid in live_ids}
        active = getattr(self._app, "_selected_queue_job_id", None)
        if active and active in live_ids:
            self._selected_ids.add(active)
        if self._anchor_id not in live_ids:
            self._anchor_id = active if active in live_ids else (
                next(iter(self._selected_ids), None)
            )

    def _sync_empty_visibility(self, jobs: list[RenderJob]) -> None:
        empty = getattr(self, "_empty_center", None)
        if empty is None:
            return
        show = (not jobs) and (not self._empty_hint_dismissed)
        empty.setVisible(show)

    def _sync_row_chrome(self, jobs: list[RenderJob]) -> None:
        """Update index badges / borders / selection without recreating cards."""
        self._row_ids = [j.id for j in jobs]
        for i, job in enumerate(jobs, start=1):
            row = self._rows.get(job.id)
            if row is None:
                continue
            try:
                idx = int(getattr(job, "queue_index", 0) or 0) or i
            except (TypeError, ValueError):
                idx = i
            row.set_index(idx, color=render_status_color(job.status, "#ffcc00"))
            border, border_w = status_border_for_job(job, jobs)
            row.set_status_border(border, border_w)
            row.set_selected(job.id in self._selected_ids)

    def _insert_row(self, job: RenderJob, index: int) -> _PortableQueueRow:
        cache_dir = _queue_cache_dir(self._app)
        jobs = self._jobs_snapshot()
        border, border_w = status_border_for_job(job, jobs)
        row = _PortableQueueRow(
            job,
            index,
            job.id in self._selected_ids,
            border_color=border,
            border_w=border_w,
            cache_dir=cache_dir,
            parent=self._host,
        )
        row.clicked.connect(self._on_row_clicked)
        row.go_to_clip_requested.connect(self.go_to_clip_requested.emit)
        row.remove_requested.connect(self._on_remove_requested)
        # Empty stub stays at 0; stretch stays last — insert before stretch.
        self._list.insertWidget(self._list.count() - 1, row)
        self._row_ids.append(job.id)
        self._rows[job.id] = row
        return row

    def _remove_row_widget(self, job_id: str) -> None:
        row = self._rows.pop(job_id, None)
        if job_id in self._row_ids:
            self._row_ids.remove(job_id)
        if row is None:
            return
        try:
            self._list.removeWidget(row)
        except RuntimeError:
            return
        _dispose_list_child(row)

    def _clear_job_rows(self) -> None:
        for job_id in list(self._row_ids):
            self._remove_row_widget(job_id)

    def _ids_are_prefix(self, existing: list[str], new: list[str]) -> bool:
        return bool(new) and existing == new[: len(existing)] and len(new) > len(existing)

    def _ids_are_order_preserving_subset(
        self, existing: list[str], new: list[str]
    ) -> bool:
        if not new or len(new) >= len(existing):
            return False
        new_set = set(new)
        if not new_set.issubset(set(existing)):
            return False
        filtered = [jid for jid in existing if jid in new_set]
        return filtered == new

    def refresh(self) -> None:
        """Sync the rail with ``render_queue`` without blanking existing cards.

        Add appends rows; delete removes that widget only. Full rebuild only when
        order changes (reorder / unexpected mismatch).
        """
        jobs = self._jobs_snapshot()
        self._sync_selection_ids(jobs)
        # Cheap reopen skip: same ids + statuses + selection → chrome already current.
        fp = (
            tuple(
                (
                    j.id,
                    getattr(getattr(j, "status", None), "value", getattr(j, "status", None)),
                    int(getattr(j, "queue_index", 0) or 0),
                )
                for j in jobs
            ),
            frozenset(self._selected_ids),
            getattr(self._app, "_selected_queue_job_id", None),
            bool(self._empty_hint_dismissed),
        )
        if getattr(self, "_queue_refresh_fp", None) == fp and (
            (not jobs and not self._row_ids)
            or (jobs and self._row_ids == [j.id for j in jobs])
        ):
            # Queue list unchanged — still refresh Add ＋ (clip may have changed).
            self._sync_add_enabled()
            return
        self._queue_refresh_fp = fp
        self._sync_title(jobs)
        job_ids = [j.id for j in jobs]
        existing_ids = list(self._row_ids)

        if not jobs:
            self._clear_job_rows()
            self._sync_empty_visibility(jobs)
            self._relayout_scroll_body()
            self._sync_add_enabled()
            return

        self._sync_empty_visibility(jobs)

        if existing_ids == job_ids and existing_ids:
            if len(self._rows) != len(job_ids):
                # ids tracked but widgets missing (e.g. row create failed mid-refresh)
                self._clear_job_rows()
                existing_ids = []
            else:
                self._sync_row_chrome(jobs)
                self._relayout_scroll_body()
                self._sync_add_enabled()
                return

        if self._ids_are_prefix(existing_ids, job_ids):
            grew_from_empty = not existing_ids
            for i, job in enumerate(jobs[len(existing_ids) :], start=len(existing_ids) + 1):
                self._insert_row(job, i)
            self._sync_row_chrome(jobs)
            self._relayout_scroll_body(allow_shrink=grew_from_empty)
            QTimer.singleShot(
                0,
                lambda shrink=grew_from_empty: self._relayout_scroll_body(
                    allow_shrink=shrink
                ),
            )
            self._sync_add_enabled()
            return

        if self._ids_are_order_preserving_subset(existing_ids, job_ids):
            to_remove = [jid for jid in existing_ids if jid not in set(job_ids)]
            for jid in to_remove:
                self._remove_row_widget(jid)
            self._sync_row_chrome(jobs)
            self._relayout_scroll_body()
            QTimer.singleShot(0, self._relayout_scroll_body)
            self._sync_add_enabled()
            return

        self._clear_job_rows()
        for i, job in enumerate(jobs, start=1):
            self._insert_row(job, i)
        self._sync_row_chrome(jobs)
        self._relayout_scroll_body()
        QTimer.singleShot(0, self._relayout_scroll_body)
        self._sync_add_enabled()

    def _apply_selection_styles(self) -> None:
        for job_id, row in self._rows.items():
            row.set_selected(job_id in self._selected_ids)

    def sync_selection(self, job_id: str | None) -> None:
        """Highlight one job without rebuilding rows (avoids Linux detach flash)."""
        if job_id:
            self._selected_ids = {job_id}
            self._anchor_id = job_id
        else:
            self._selected_ids = set()
            self._anchor_id = None
        self._apply_selection_styles()

    def deck_select_relative(self, delta: int) -> str | None:
        """Gamepad ▲▼ — move queue highlight without activating the job."""
        ids = list(self._row_ids)
        if not ids:
            return None
        cur = getattr(self._app, "_selected_queue_job_id", None)
        if cur not in ids:
            cur = self._anchor_id if self._anchor_id in ids else None
        if cur not in ids and self._selected_ids:
            for jid in ids:
                if jid in self._selected_ids:
                    cur = jid
                    break
        if cur not in ids:
            cur = ids[0]
        idx = ids.index(cur)
        nxt = max(0, min(len(ids) - 1, idx + int(delta)))
        job_id = ids[nxt]
        self.sync_selection(job_id)
        row = self._rows.get(job_id)
        if row is not None:
            _scroll_child_visible(row)
        return job_id

    def deck_activate_selected(self) -> None:
        """Gamepad A in queue zone — same as clicking the highlighted row."""
        job_id = getattr(self._app, "_selected_queue_job_id", None)
        if job_id not in self._row_ids and self._selected_ids:
            for jid in self._row_ids:
                if jid in self._selected_ids:
                    job_id = jid
                    break
        if job_id and job_id in self._row_ids:
            self.job_selected.emit(job_id)

    def _on_row_clicked(self, job_id: str, mods) -> None:
        if getattr(self._app, "_clips_scan_active", False):
            if hasattr(self._app, "set_status"):
                self._app.set_status("Library is still loading — Queue is locked.")
            return
        mods = mods or Qt.KeyboardModifier.NoModifier
        if mods & _TOGGLE_SELECT_MODIFIERS:
            if job_id in self._selected_ids:
                self._selected_ids.discard(job_id)
            else:
                self._selected_ids.add(job_id)
            self._anchor_id = job_id
            self._apply_selection_styles()
            return

        if mods & Qt.KeyboardModifier.ShiftModifier:
            if self._anchor_id and self._anchor_id in self._row_ids and job_id in self._row_ids:
                a = self._row_ids.index(self._anchor_id)
                b = self._row_ids.index(job_id)
                lo, hi = sorted((a, b))
                self._selected_ids = set(self._row_ids[lo : hi + 1])
            else:
                self._selected_ids = {job_id}
                self._anchor_id = job_id
            self._apply_selection_styles()
            return

        self._selected_ids = {job_id}
        self._anchor_id = job_id
        self._apply_selection_styles()
        if job_id and job_id == getattr(self._app, "_selected_queue_job_id", None):
            job = None
            if hasattr(self._app, "render_queue"):
                job = self._app.render_queue.get(job_id)
            path = job.clip_path if job is not None else None
            playing = False
            if path and hasattr(self._app, "_is_clip_actively_previewing"):
                try:
                    playing = bool(self._app._is_clip_actively_previewing(path))
                except Exception:
                    playing = False
            if playing:
                return
        self.job_selected.emit(job_id)

    def _on_remove_requested(self, job_id: str) -> None:
        if job_id in self._selected_ids and len(self._selected_ids) > 1:
            ids = list(self._selected_ids)
        else:
            ids = [job_id]
        if hasattr(self._app, "remove_queue_jobs"):
            self._app.remove_queue_jobs(ids)
        elif hasattr(self._app, "remove_queue_job"):
            for jid in ids:
                self._app.remove_queue_job(jid)
        self._selected_ids -= set(ids)
        # Controller already syncs the rail incrementally — do not rebuild.

    def _relayout_scroll_body(self, *, allow_shrink: bool = True) -> None:
        """Pin scroll-widget min height to card stack so QScrollArea cannot squash."""
        host = getattr(self, "_host", None)
        if host is None:
            return
        try:
            if allow_shrink:
                host.setMinimumHeight(0)
            host.updateGeometry()
            hint_h = max(int(host.sizeHint().height()), 1)
            if allow_shrink:
                host.setMinimumHeight(hint_h)
            else:
                host.setMinimumHeight(max(int(host.minimumHeight()), hint_h))
            scroll = getattr(self, "_scroll", None)
            if scroll is not None:
                scroll.updateGeometry()
        except RuntimeError:
            return

    def _sync_add_enabled(self) -> None:
        resolve = getattr(self._app, "_resolve_export_clip_path", None)
        ok = False
        if callable(resolve):
            try:
                ok = bool(resolve())
            except Exception:
                ok = False
        self._btn_add.setEnabled(
            ok
            and not getattr(self._app, "_is_rendering", False)
            and not getattr(self._app, "_queue_add_busy", False)
        )

    def _on_add_current(self) -> None:
        resolve = getattr(self._app, "_resolve_export_clip_path", None)
        path = resolve() if callable(resolve) else None
        if not path:
            return
        self._btn_add.setEnabled(False)
        if hasattr(self._app, "add_clip_to_render_queue"):
            self._app.add_clip_to_render_queue(path)
        if not getattr(self._app, "_queue_add_busy", False):
            self._sync_add_enabled()

    def _on_history(self) -> None:
        if hasattr(self._app, "show_render_queue_history"):
            self._app.show_render_queue_history()

    def _on_clear(self) -> None:
        if hasattr(self._app, "clear_render_queue"):
            self._app.clear_render_queue()
        # Empty-queue path already refreshes the rail.
