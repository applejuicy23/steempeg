"""Non-modal Trim Advanced (TA) window for Multi-Trim editing and sync."""
from __future__ import annotations

import os
from collections.abc import Callable

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QColor, QIcon, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.trim_model import (
    TrimSegment,
    TrimSnapshot,
    format_trim_ms,
    parse_trim_ms,
)
from steempeg.infra.paths import get_resource_path
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.icon_utils import apply_square_icon, square_fit_pixmap
from steempeg.ui.message_dialog import dialog_theme
from steempeg.ui.player.trim_controller import TrimStateController
from steempeg.ui.widgets.dialog_chrome import SteempegDialog

_COL_SEG = 0
_COL_START = 1
_COL_END = 2
_COL_DUR = 3

_TABLE_ROW_H = 36
_SWATCH_LIST_PX = 12
_SWATCH_HEAD_PX = 16


def _hint_qss() -> str:
    return (
        f"color: {tok.TEXT_MUTED}; font-size: 12px; background: transparent; "
        f"font-family: {tok.FONT_APP};"
    )


def _section_qss() -> str:
    return (
        f"color: {tok.TEXT_TITLE}; font-size: 13px; font-weight: bold; "
        f"background: transparent; font-family: {tok.FONT_APP};"
    )


def _swatch_pixmap(hex_color: str, size: int) -> QPixmap:
    """Paint a crisp circular segment-color badge."""
    pix = QPixmap(size, size)
    pix.fill(Qt.GlobalColor.transparent)
    color = QColor(hex_color)
    if not color.isValid():
        color = QColor("#ffcc00")
    painter = QPainter(pix)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
    painter.setBrush(color)
    inset = 1.5
    painter.drawEllipse(inset, inset, size - inset * 2.0, size - inset * 2.0)
    painter.end()
    return pix


class _TimeLineEdit(QLineEdit):
    """Timecode field where Escape reverts edits instead of closing TA."""

    escape_pressed = Signal()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class TrimAdvancedDialog(SteempegDialog):
    """Compact, non-modal Multi-Trim editor synced with ``TrimStateController``."""

    def __init__(
        self,
        controller: TrimStateController,
        *,
        app=None,
        parent=None,
        get_playhead_ms: Callable[[], float] | None = None,
        seek_to_ms: Callable[[float], None] | None = None,
        **theme_kwargs,
    ) -> None:
        if not theme_kwargs.get("bar_color"):
            theme_kwargs = {**dialog_theme(parent), **theme_kwargs}
        trim_bar_icon = get_resource_path("trim_icon.png")
        super().__init__(
            "Trim Advanced",
            parent,
            bar_icon=trim_bar_icon if os.path.isfile(trim_bar_icon) else None,
            **theme_kwargs,
        )
        self._controller = controller
        self._app = app
        self._get_playhead_ms = get_playhead_ms
        self._seek_to_ms = seek_to_ms

        self._row_ids: tuple[str, ...] = ()
        self._rendered_rows: dict[str, tuple[str, str, str, str, str]] = {}
        self._swatch_icons: dict[str, QIcon] = {}
        self._active_seg_id: str | None = None
        self._dirty_fields: set[QLineEdit] = set()
        self._syncing_from_model = False
        self._table_rebuild_count = 0
        self._signals_connected = False

        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(740, 420)
        self.resize(880, 500)

        root = self.content_layout
        root.setSpacing(10)

        self._build_header(root)
        self._build_body(root)
        self._build_footer(root)

        self._apply_trim_form_chrome()
        self._connect_controller()
        self._sync_from_controller(self._controller.snapshot, force_fields=True)

    # -- UI construction ------------------------------------------------------

    def _build_header(self, root: QVBoxLayout) -> None:
        from steempeg.ui.icon_assets import load_pixmap

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)

        icon_lbl = QLabel()
        pix = load_pixmap("trim_icon.png", 26)
        if pix.isNull():
            raw = get_resource_path("trim_icon.png")
            if os.path.isfile(raw):
                pix = square_fit_pixmap(QPixmap(raw), 26, dpr=1.0)
        apply_square_icon(icon_lbl, pix, 28)
        icon_lbl.setStyleSheet("background: transparent;")
        header.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        title = QLabel("Trim Advanced")
        title.setStyleSheet(tok.STYLE_PANEL_TITLE)
        header.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)

        header.addStretch(1)

        self._lbl_summary = QLabel("")
        self._lbl_summary.setStyleSheet(_hint_qss())
        header.addWidget(self._lbl_summary, 0, Qt.AlignmentFlag.AlignVCenter)
        root.addLayout(header)

    def _build_body(self, root: QVBoxLayout) -> None:
        columns = QHBoxLayout()
        columns.setSpacing(14)

        left = QVBoxLayout()
        left.setSpacing(8)
        lbl_list = QLabel("Segments")
        lbl_list.setStyleSheet(_section_qss())
        left.addWidget(lbl_list)

        self._table = QTableWidget(0, 4)
        self._table.setObjectName("trimSegmentTable")
        self._table.setHorizontalHeaderLabels(["#", "Start", "End", "Duration"])
        for col, align in (
            (_COL_SEG, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            (_COL_START, Qt.AlignmentFlag.AlignCenter),
            (_COL_END, Qt.AlignmentFlag.AlignCenter),
            (_COL_DUR, Qt.AlignmentFlag.AlignCenter),
        ):
            hdr_item = self._table.horizontalHeaderItem(col)
            if hdr_item is not None:
                hdr_item.setTextAlignment(align)
        self._table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._table.setAlternatingRowColors(False)
        self._table.setShowGrid(False)
        self._table.setWordWrap(False)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(_TABLE_ROW_H)
        self._table.setIconSize(QSize(_SWATCH_LIST_PX, _SWATCH_LIST_PX))
        self._table.setMinimumWidth(420)
        self._table.setMinimumHeight(220)

        hdr = self._table.horizontalHeader()
        hdr.setSectionsClickable(False)
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(_COL_SEG, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(_COL_SEG, 72)
        hdr.setSectionResizeMode(_COL_START, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_END, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_DUR, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(_COL_DUR, 104)

        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self._table.itemDoubleClicked.connect(self._on_table_double_clicked)
        left.addWidget(self._table, 1)

        left_btns = QHBoxLayout()
        left_btns.setSpacing(6)
        self._btn_add = QPushButton("+ Add Trim")
        self._btn_add.setObjectName("trimPrimaryAction")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.clicked.connect(self._on_add_trim)

        self._btn_undo = QPushButton("Undo")
        self._btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_undo.setToolTip("Undo last trim change (Ctrl+Z)")
        self._btn_undo.clicked.connect(self._on_undo)

        self._btn_redo = QPushButton("Redo")
        self._btn_redo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_redo.setToolTip("Redo trim change (Ctrl+Y)")
        self._btn_redo.clicked.connect(self._on_redo)

        left_btns.addWidget(self._btn_add, 1)
        left_btns.addWidget(self._btn_undo)
        left_btns.addWidget(self._btn_redo)
        left.addLayout(left_btns)

        columns.addLayout(left, 7)

        right = QVBoxLayout()
        right.setSpacing(8)
        self._right_stack = QStackedWidget()

        empty_page = QWidget()
        empty_lay = QVBoxLayout(empty_page)
        empty_lay.setContentsMargins(12, 12, 12, 12)
        empty_lay.setSpacing(10)
        empty_lay.addStretch(1)
        self._lbl_empty = QLabel("No active trim ranges")
        self._lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty.setStyleSheet(_hint_qss())
        empty_lay.addWidget(self._lbl_empty)
        self._btn_create_empty = QPushButton("+ Create Trim")
        self._btn_create_empty.setObjectName("trimPrimaryAction")
        self._btn_create_empty.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_create_empty.clicked.connect(self._on_add_trim)
        empty_lay.addWidget(self._btn_create_empty, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addStretch(1)

        editor_page = QWidget()
        ed = QVBoxLayout(editor_page)
        ed.setContentsMargins(0, 0, 0, 0)
        ed.setSpacing(8)

        ed_head = QHBoxLayout()
        ed_head.setSpacing(8)
        self._ed_swatch = QLabel()
        self._ed_swatch.setFixedSize(_SWATCH_HEAD_PX, _SWATCH_HEAD_PX)
        self._ed_title = QLabel("Trim #1")
        self._ed_title.setStyleSheet(_section_qss())
        self._ed_id_lbl = QLabel("")
        self._ed_id_lbl.setStyleSheet(_hint_qss())
        self._ed_dur_lbl = QLabel("")
        self._ed_dur_lbl.setStyleSheet(_hint_qss())
        ed_head.addWidget(self._ed_swatch, 0, Qt.AlignmentFlag.AlignVCenter)
        ed_head.addWidget(self._ed_title, 0, Qt.AlignmentFlag.AlignVCenter)
        ed_head.addWidget(self._ed_id_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        ed_head.addStretch(1)
        ed_head.addWidget(self._ed_dur_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
        ed.addLayout(ed_head)

        lbl_start = QLabel("Start")
        lbl_start.setStyleSheet(_hint_qss())
        ed.addWidget(lbl_start)
        start_row = QHBoxLayout()
        start_row.setSpacing(6)
        self._start_edit = _TimeLineEdit()
        self._start_edit.setPlaceholderText("MM:SS.mmm")
        self._start_edit.textEdited.connect(lambda _t: self._on_field_edited(self._start_edit))
        self._start_edit.returnPressed.connect(
            lambda: self._commit_bound(True, revert_on_invalid=False)
        )
        self._start_edit.editingFinished.connect(
            lambda: self._commit_bound(True, revert_on_invalid=True)
        )
        self._start_edit.escape_pressed.connect(lambda: self._revert_field(True))
        self._btn_start_playhead = QPushButton("Playhead")
        self._btn_start_playhead.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start_playhead.setToolTip("Set Start to current playhead")
        self._btn_start_playhead.clicked.connect(self._on_start_playhead)
        start_row.addWidget(self._start_edit, 1)
        start_row.addWidget(self._btn_start_playhead)
        ed.addLayout(start_row)

        self._lbl_start_bounds = QLabel("")
        self._lbl_start_bounds.setStyleSheet(_hint_qss())
        ed.addWidget(self._lbl_start_bounds)

        lbl_end = QLabel("End")
        lbl_end.setStyleSheet(_hint_qss())
        ed.addWidget(lbl_end)
        end_row = QHBoxLayout()
        end_row.setSpacing(6)
        self._end_edit = _TimeLineEdit()
        self._end_edit.setPlaceholderText("MM:SS.mmm")
        self._end_edit.textEdited.connect(lambda _t: self._on_field_edited(self._end_edit))
        self._end_edit.returnPressed.connect(
            lambda: self._commit_bound(False, revert_on_invalid=False)
        )
        self._end_edit.editingFinished.connect(
            lambda: self._commit_bound(False, revert_on_invalid=True)
        )
        self._end_edit.escape_pressed.connect(lambda: self._revert_field(False))
        self._btn_end_playhead = QPushButton("Playhead")
        self._btn_end_playhead.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_end_playhead.setToolTip("Set End to current playhead")
        self._btn_end_playhead.clicked.connect(self._on_end_playhead)
        end_row.addWidget(self._end_edit, 1)
        end_row.addWidget(self._btn_end_playhead)
        ed.addLayout(end_row)

        self._lbl_end_bounds = QLabel("")
        self._lbl_end_bounds.setStyleSheet(_hint_qss())
        ed.addWidget(self._lbl_end_bounds)

        self._lbl_validation = QLabel("")
        self._lbl_validation.setWordWrap(True)
        self._lbl_validation.setMinimumHeight(20)
        self._lbl_validation.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._set_validation_message("")
        ed.addWidget(self._lbl_validation)

        ed.addStretch(1)

        actions = QHBoxLayout()
        actions.setSpacing(6)
        self._btn_split = QPushButton("Split")
        self._btn_split.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_split.setToolTip("Split segment at playhead (or midpoint)")
        self._btn_split.clicked.connect(self._on_split_segment)

        self._btn_jump = QPushButton("Jump to Start")
        self._btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_jump.clicked.connect(self._on_jump_to_start)

        self._btn_remove = QPushButton("Remove Trim")
        self._btn_remove.setObjectName("trimDangerAction")
        self._btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_remove.clicked.connect(self._on_remove_segment)

        actions.addWidget(self._btn_split)
        actions.addWidget(self._btn_jump)
        actions.addWidget(self._btn_remove)
        ed.addLayout(actions)

        self._right_stack.addWidget(empty_page)
        self._right_stack.addWidget(editor_page)
        right.addWidget(self._right_stack, 1)

        columns.addLayout(right, 5)
        root.addLayout(columns, 1)

    def _build_footer(self, root: QVBoxLayout) -> None:
        foot = QHBoxLayout()
        foot.setSpacing(8)
        self._btn_clear_all = QPushButton("Clear all")
        self._btn_clear_all.setObjectName("trimFooterDanger")
        self._btn_clear_all.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear_all.clicked.connect(self._on_clear_all)
        foot.addWidget(self._btn_clear_all)

        foot.addStretch(1)

        self._btn_close = QPushButton("Close")
        self._btn_close.setObjectName("trimFooterSecondary")
        self._btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_close.clicked.connect(self.accept)
        foot.addWidget(self._btn_close)
        root.addLayout(foot)

    # -- Theme integration ----------------------------------------------------

    def apply_ui_theme_chrome(self) -> None:
        """Live-retint when Settings switches UI theme while TA is open."""
        super().apply_ui_theme_chrome()
        self._apply_trim_form_chrome()

    def _apply_trim_form_chrome(self) -> None:
        from steempeg.ui.library.library_styles import install_library_vertical_scrollbar
        from steempeg.ui.window_chrome import _TrafficLight

        field_qss = ut.marker_settings_field_stylesheet()
        host_qss = ut.marker_settings_list_host_stylesheet()
        primary = ut.update_center_btn_primary_stylesheet()
        secondary = ut.settings_dialog_secondary_button_stylesheet()
        danger = ut.dialog_btn_danger_stylesheet()
        about_sec = ut.about_secondary_button_stylesheet()
        about_danger = ut.about_danger_button_stylesheet()

        self._table.setStyleSheet(host_qss)
        install_library_vertical_scrollbar(self._table)
        for edit in (self._start_edit, self._end_edit):
            edit.setStyleSheet(field_qss)

        for btn in self.findChildren(QPushButton):
            if isinstance(btn, _TrafficLight):
                btn.update()
                continue
            name = (btn.objectName() or "").strip()
            if name == "trimFooterSecondary":
                btn.setStyleSheet(about_sec)
            elif name == "trimFooterDanger":
                btn.setStyleSheet(about_danger)
            elif name == "trimPrimaryAction":
                btn.setStyleSheet(primary)
            elif name == "trimDangerAction":
                btn.setStyleSheet(danger)
            else:
                btn.setStyleSheet(secondary)

    # -- Controller wiring & cleanup ------------------------------------------

    def _connect_controller(self) -> None:
        if self._signals_connected:
            return
        self._controller.state_changed.connect(self._on_controller_state_changed)
        self._controller.active_segment_changed.connect(self._on_active_changed)
        self._controller.history_changed.connect(self._on_history_changed)
        self._controller.duration_changed.connect(self._on_duration_changed)
        self._signals_connected = True

    def _disconnect_controller(self) -> None:
        if not self._signals_connected:
            return
        for sig, slot in (
            (self._controller.state_changed, self._on_controller_state_changed),
            (self._controller.active_segment_changed, self._on_active_changed),
            (self._controller.history_changed, self._on_history_changed),
            (self._controller.duration_changed, self._on_duration_changed),
        ):
            try:
                sig.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
        self._signals_connected = False

    def closeEvent(self, event) -> None:
        self._disconnect_controller()
        if self._app is not None and getattr(self._app, "_trim_advanced_dlg", None) is self:
            self._app._trim_advanced_dlg = None
        super().closeEvent(event)

    # -- Helper queries -------------------------------------------------------

    def _playhead_ms(self) -> float:
        if callable(self._get_playhead_ms):
            try:
                return float(self._get_playhead_ms())
            except Exception:
                return 0.0
        canvas = getattr(getattr(self._app, "custom_timeline", None), "canvas", None)
        if canvas is not None:
            return float(getattr(canvas, "visual_ms", 0) or 0)
        return 0.0

    def _seek_ms(self, ms: float) -> None:
        if callable(self._seek_to_ms):
            try:
                self._seek_to_ms(float(ms))
            except Exception:
                pass
            return
        tl = getattr(self._app, "custom_timeline", None)
        if tl is not None and hasattr(tl, "force_jump"):
            tl.force_jump(float(ms))

    def _force_hours(self) -> bool:
        return self._controller.duration_ms >= 3_600_000

    def _swatch_icon(self, hex_color: str) -> QIcon:
        icon = self._swatch_icons.get(hex_color)
        if icon is None:
            icon = QIcon(_swatch_pixmap(hex_color, _SWATCH_LIST_PX))
            self._swatch_icons[hex_color] = icon
        return icon

    def _set_validation_message(self, text: str, *, error: bool = False) -> None:
        if not text:
            self._lbl_validation.setText("")
            self._lbl_validation.setStyleSheet(_hint_qss())
            return
        color = "#f87171" if error else "#fbbf24"
        self._lbl_validation.setText(text)
        self._lbl_validation.setStyleSheet(
            f"color: {color}; font-size: 12px; background: transparent; "
            f"font-family: {tok.FONT_APP};"
        )

    def _clear_legacy_staging(self) -> None:
        canvas = getattr(getattr(self._app, "custom_timeline", None), "canvas", None)
        if canvas is not None and hasattr(canvas, "_clear_legacy_trim_staging"):
            canvas._clear_legacy_trim_staging()

    def _split_target_ms(self, seg: TrimSegment) -> int | None:
        playhead = self._playhead_ms()
        if self._controller.can_split_at(playhead, seg.id):
            return int(round(playhead))
        midpoint = (seg.start_ms + seg.end_ms) // 2
        if self._controller.can_split_at(midpoint, seg.id):
            return midpoint
        return None

    # -- Model -> TA sync -----------------------------------------------------

    def _on_controller_state_changed(self, snapshot: TrimSnapshot) -> None:
        src = self._controller.last_change_source
        force_fields = src in (
            "undo",
            "redo",
            "load_snapshot",
            "load_dict",
            "disable",
            "set_duration",
        )
        self._sync_from_controller(snapshot, force_fields=force_fields)

    def _on_active_changed(self, _active_id) -> None:
        self._sync_from_controller(self._controller.snapshot, force_fields=True)

    def _on_history_changed(self, can_undo: bool, can_redo: bool) -> None:
        self._btn_undo.setEnabled(bool(can_undo))
        self._btn_redo.setEnabled(bool(can_redo))

    def _on_duration_changed(self, _duration_ms: int) -> None:
        self._sync_from_controller(self._controller.snapshot, force_fields=True)

    def _sync_from_controller(
        self,
        snapshot: TrimSnapshot,
        *,
        force_fields: bool = False,
    ) -> None:
        self._syncing_from_model = True
        try:
            segs = snapshot.segments if snapshot.enabled else ()
            force_hrs = self._force_hours()
            active_changed = snapshot.active_segment_id != self._active_seg_id
            if active_changed:
                self._active_seg_id = snapshot.active_segment_id
                force_fields = True
            if force_fields:
                self._dirty_fields.clear()
                self._set_validation_message("")

            self._sync_table(segs, snapshot.active_segment_id, force_hrs)
            self._sync_editor(segs, snapshot, force_hrs, force_fields=force_fields)
            self._sync_summary_and_actions(segs, snapshot, force_hrs)
        finally:
            self._syncing_from_model = False

    def _sync_table(
        self,
        segs: tuple[TrimSegment, ...],
        active_id: str | None,
        force_hours: bool,
    ) -> None:
        new_ids = tuple(seg.id for seg in segs)
        if new_ids != self._row_ids:
            with QSignalBlocker(self._table):
                self._table.setRowCount(len(segs))
                self._rendered_rows.clear()
                for row_idx, seg in enumerate(segs):
                    self._table.setRowHeight(row_idx, _TABLE_ROW_H)
                    self._write_table_row(row_idx, seg, force_hours)
            self._row_ids = new_ids
            self._table_rebuild_count += 1
        else:
            for row_idx, seg in enumerate(segs):
                self._write_table_row(row_idx, seg, force_hours)

        current_row = self._table.currentRow()
        current_id = self._row_ids[current_row] if 0 <= current_row < len(self._row_ids) else None
        if active_id != current_id:
            with QSignalBlocker(self._table):
                if active_id and active_id in self._row_ids:
                    self._table.selectRow(self._row_ids.index(active_id))
                else:
                    self._table.clearSelection()

    def _write_table_row(
        self,
        row_idx: int,
        seg: TrimSegment,
        force_hours: bool,
    ) -> None:
        idx_text = f"#{row_idx + 1}"
        start_text = format_trim_ms(seg.start_ms, force_hours=force_hours)
        end_text = format_trim_ms(seg.end_ms, force_hours=force_hours)
        dur_text = format_trim_ms(seg.duration_ms, force_hours=force_hours)
        row_state = (idx_text, seg.color, start_text, end_text, dur_text)
        if self._rendered_rows.get(seg.id) == row_state:
            return

        item_num = self._table.item(row_idx, _COL_SEG)
        if item_num is None:
            item_num = QTableWidgetItem()
            item_num.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self._table.setItem(row_idx, _COL_SEG, item_num)
        item_num.setText(idx_text)
        item_num.setIcon(self._swatch_icon(seg.color))
        item_num.setData(Qt.ItemDataRole.UserRole, seg.id)

        for col, text in (
            (_COL_START, start_text),
            (_COL_END, end_text),
            (_COL_DUR, dur_text),
        ):
            item = self._table.item(row_idx, col)
            if item is None:
                item = QTableWidgetItem()
                item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
                self._table.setItem(row_idx, col, item)
            if item.text() != text:
                item.setText(text)
        self._rendered_rows[seg.id] = row_state

    def _sync_editor(
        self,
        segs: tuple[TrimSegment, ...],
        snapshot: TrimSnapshot,
        force_hours: bool,
        *,
        force_fields: bool,
    ) -> None:
        seg = snapshot.active_segment
        if seg is None and segs:
            seg = segs[0]
        if seg is None or not snapshot.is_trim_mode:
            self._right_stack.setCurrentIndex(0)
            self._btn_create_empty.setEnabled(self._controller.duration_ms > 0)
            return

        self._right_stack.setCurrentIndex(1)
        idx = self._controller.index_of(seg.id)
        self._ed_swatch.setPixmap(_swatch_pixmap(seg.color, _SWATCH_HEAD_PX))
        self._ed_title.setText(f"Trim #{idx + 1 if idx >= 0 else 1}")
        self._ed_id_lbl.setText(f"ID: {seg.id}")
        self._ed_dur_lbl.setText(
            f"Duration: {format_trim_ms(seg.duration_ms, force_hours=force_hours)}"
        )

        self._update_field_text(
            self._start_edit,
            format_trim_ms(seg.start_ms, force_hours=force_hours),
            force=force_fields,
        )
        self._update_field_text(
            self._end_edit,
            format_trim_ms(seg.end_ms, force_hours=force_hours),
            force=force_fields,
        )

        bounds = self._controller.neighbor_bounds(seg.id)
        min_len = self._controller.effective_min_segment_ms
        if bounds is not None:
            left_limit, right_limit = bounds
            max_start = max(left_limit, seg.end_ms - min_len)
            min_end = min(right_limit, seg.start_ms + min_len)
            self._lbl_start_bounds.setText(
                f"Allowed: {format_trim_ms(left_limit, force_hours=force_hours)} – "
                f"{format_trim_ms(max_start, force_hours=force_hours)}"
            )
            self._lbl_end_bounds.setText(
                f"Allowed: {format_trim_ms(min_end, force_hours=force_hours)} – "
                f"{format_trim_ms(right_limit, force_hours=force_hours)}"
            )
        else:
            self._lbl_start_bounds.setText("")
            self._lbl_end_bounds.setText("")

        self._btn_split.setEnabled(self._split_target_ms(seg) is not None)
        self._btn_jump.setEnabled(True)
        self._btn_remove.setEnabled(True)

    def _update_field_text(self, edit: QLineEdit, formatted: str, *, force: bool) -> None:
        if not force and edit.hasFocus() and edit in self._dirty_fields:
            return
        self._dirty_fields.discard(edit)
        if edit.text() != formatted:
            with QSignalBlocker(edit):
                edit.setText(formatted)

    def _sync_summary_and_actions(
        self,
        segs: tuple[TrimSegment, ...],
        snapshot: TrimSnapshot,
        force_hours: bool,
    ) -> None:
        if snapshot.is_trim_mode and segs:
            count = len(segs)
            noun = "segment" if count == 1 else "segments"
            total = format_trim_ms(snapshot.total_duration_ms, force_hours=force_hours)
            self._lbl_summary.setText(f"{count} {noun} • Total {total}")
        elif self._controller.duration_ms > 0:
            clip_dur = format_trim_ms(self._controller.duration_ms, force_hours=force_hours)
            self._lbl_summary.setText(f"No trim segments • Clip {clip_dur}")
        else:
            self._lbl_summary.setText("No clip loaded")

        has_free = bool(self._controller.free_gaps())
        self._btn_add.setEnabled(has_free)
        self._btn_create_empty.setEnabled(self._controller.duration_ms > 0 and has_free)
        self._btn_undo.setEnabled(self._controller.can_undo)
        self._btn_redo.setEnabled(self._controller.can_redo)
        self._btn_clear_all.setEnabled(snapshot.is_trim_mode)

    # -- TA -> Model actions --------------------------------------------------

    def _on_table_selection_changed(self) -> None:
        if self._syncing_from_model:
            return
        row = self._table.currentRow()
        if not (0 <= row < len(self._row_ids)):
            return
        seg_id = self._row_ids[row]
        self._controller.set_active_segment(seg_id)

    def _on_table_double_clicked(self, item: QTableWidgetItem) -> None:
        row = item.row()
        if not (0 <= row < len(self._row_ids)):
            return
        seg = self._controller.get_segment(self._row_ids[row])
        if seg is not None:
            self._seek_ms(seg.start_ms)

    def _on_field_edited(self, edit: QLineEdit) -> None:
        if self._syncing_from_model:
            return
        self._dirty_fields.add(edit)
        self._set_validation_message("")

    def _revert_field(self, is_start: bool) -> None:
        edit = self._start_edit if is_start else self._end_edit
        self._dirty_fields.discard(edit)
        self._set_validation_message("")
        seg = self._controller.active_segment
        if seg is None:
            return
        ms = seg.start_ms if is_start else seg.end_ms
        formatted = format_trim_ms(ms, force_hours=self._force_hours())
        with QSignalBlocker(edit):
            edit.setText(formatted)
        edit.selectAll()

    def _commit_bound(self, is_start: bool, *, revert_on_invalid: bool) -> None:
        if self._syncing_from_model:
            return
        edit = self._start_edit if is_start else self._end_edit
        if edit not in self._dirty_fields:
            return
        seg = self._controller.active_segment
        if seg is None:
            self._dirty_fields.discard(edit)
            return

        parsed = parse_trim_ms(edit.text())
        if parsed is None:
            self._set_validation_message(
                "Invalid time format (use MM:SS.mmm, HH:MM:SS.mmm, or seconds)",
                error=True,
            )
            if revert_on_invalid:
                self._revert_field(is_start)
            return

        self._clear_legacy_staging()
        self._dirty_fields.discard(edit)
        if is_start:
            updated = self._controller.update_segment(
                seg.id, start_ms=parsed, clamp=True, record_undo=True
            )
        else:
            updated = self._controller.update_segment(
                seg.id, end_ms=parsed, clamp=True, record_undo=True
            )

        live = self._controller.get_segment(seg.id)
        if live is None:
            return
        actual = live.start_ms if is_start else live.end_ms
        formatted = format_trim_ms(actual, force_hours=self._force_hours())
        with QSignalBlocker(edit):
            edit.setText(formatted)

        if updated is not None and actual != parsed:
            bounds = self._controller.neighbor_bounds(seg.id)
            if bounds is not None:
                min_len = self._controller.effective_min_segment_ms
                if is_start:
                    lo = bounds[0]
                    hi = max(lo, live.end_ms - min_len)
                else:
                    lo = min(bounds[1], live.start_ms + min_len)
                    hi = bounds[1]
                self._set_validation_message(
                    f"Adjusted to allowed range ("
                    f"{format_trim_ms(lo, force_hours=self._force_hours())} – "
                    f"{format_trim_ms(hi, force_hours=self._force_hours())})"
                )
        else:
            self._set_validation_message("")

    def _on_add_trim(self) -> None:
        self._clear_legacy_staging()
        slot = self._controller.find_free_slot(self._playhead_ms())
        if slot is None:
            self._set_validation_message("No free space available for a new Trim segment")
            return
        seg = self._controller.add_segment(
            slot[0], slot[1], activate=True, clamp=True, record_undo=True
        )
        if seg is None:
            self._set_validation_message("Could not create a Trim segment in this range")
        else:
            self._set_validation_message("")

    def _on_split_segment(self) -> None:
        seg = self._controller.active_segment
        if seg is None:
            return
        target_ms = self._split_target_ms(seg)
        if target_ms is None:
            self._set_validation_message("Segment is too short to split cleanly")
            return
        self._clear_legacy_staging()
        result = self._controller.split_segment(
            seg.id, target_ms, activate_right=True, record_undo=True
        )
        if result is None:
            self._set_validation_message("Segment is too short to split cleanly")
        else:
            self._set_validation_message("")

    def _on_remove_segment(self) -> None:
        seg = self._controller.active_segment
        if seg is None:
            return
        self._clear_legacy_staging()
        self._controller.remove_segment(seg.id, record_undo=True)
        self._set_validation_message("")

    def _on_clear_all(self) -> None:
        self._clear_legacy_staging()
        self._controller.disable(record_undo=True)
        self._set_validation_message("")

    def _on_start_playhead(self) -> None:
        self._clear_legacy_staging()
        self._dirty_fields.discard(self._start_edit)
        self._controller.set_active_start_to(
            self._playhead_ms(), uno_reverse=True, record_undo=True
        )
        self._set_validation_message("")

    def _on_end_playhead(self) -> None:
        self._clear_legacy_staging()
        self._dirty_fields.discard(self._end_edit)
        self._controller.set_active_end_to(
            self._playhead_ms(), uno_reverse=True, record_undo=True
        )
        self._set_validation_message("")

    def _on_jump_to_start(self) -> None:
        seg = self._controller.active_segment
        if seg is not None:
            self._seek_ms(seg.start_ms)

    def _on_undo(self) -> None:
        self._clear_legacy_staging()
        self._controller.undo()

    def _on_redo(self) -> None:
        self._clear_legacy_staging()
        self._controller.redo()


def _dismiss_timeline_hover_tools(app) -> None:
    canvas = getattr(getattr(app, "custom_timeline", None), "canvas", None)
    if canvas is not None:
        try:
            if hasattr(canvas, "_hide_hover_preview"):
                canvas._hide_hover_preview()
            tip = getattr(canvas, "text_tooltip", None)
            if tip is not None:
                tip.hide()
        except RuntimeError:
            pass


def show_trim_advanced_dialog(app) -> TrimAdvancedDialog | None:
    """Open the non-modal Trim Advanced window linked to ``TimelineCanvas``."""
    _dismiss_timeline_hover_tools(app)
    existing = getattr(app, "_trim_advanced_dlg", None)
    if existing is not None:
        try:
            if existing.isVisible():
                existing.raise_()
                existing.activateWindow()
                return existing
        except RuntimeError:
            pass
        app._trim_advanced_dlg = None

    canvas = getattr(getattr(app, "custom_timeline", None), "canvas", None)
    controller = getattr(canvas, "trim_controller", None) if canvas is not None else None
    if controller is None:
        return None

    dlg = TrimAdvancedDialog(
        controller,
        app=app,
        parent=getattr(app, "ui", None),
    )
    dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
    app._trim_advanced_dlg = dlg

    def _on_finished(*_args) -> None:
        if getattr(app, "_trim_advanced_dlg", None) is dlg:
            app._trim_advanced_dlg = None

    dlg.finished.connect(_on_finished)
    dlg.show()
    return dlg
