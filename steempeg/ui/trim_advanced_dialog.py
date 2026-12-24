"""Non-modal Trim Advanced (TA) window for Multi-Trim editing and sync."""
from __future__ import annotations

import os
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QPixmap,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.trim_model import (
    EXPORT_MODE_JOINED,
    EXPORT_MODE_SEPARATE,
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
from steempeg.ui.pro_appearance import accent_qcolor
from steempeg.ui.widgets.combo_chrome import (
    apply_dark_combo_popup,
    compact_combo_stylesheet,
    install_wide_contents_combo_popup,
)
from steempeg.ui.widgets.dialog_chrome import SteempegDialog
from steempeg.ui.widgets.pro_badge import ProBadge

_SEQ_ROLE_COLOR = Qt.ItemDataRole.UserRole + 1
_SEQ_ROLE_TITLE = Qt.ItemDataRole.UserRole + 2
_SEQ_ROLE_META = Qt.ItemDataRole.UserRole + 3
_SEQ_CHIP_H = 52
_SEQ_CHIP_MIN_W = 128
_SEQ_CHIP_MAX_W = 176
_SEQ_CHIPS_PER_ROW = 6
_SEQ_DOT_PX = 10

_COL_SEG = 0
_COL_START = 1
_COL_END = 2
_COL_DUR = 3
_COL_ACT = 4

_TABLE_ROW_H = 36
_SWATCH_LIST_PX = 12
_SWATCH_HEAD_PX = 14
_TA_ICON_CACHE: dict[tuple[str, int, str], QIcon] = {}


def _hint_qss() -> str:
    return (
        f"color: {tok.TEXT_MUTED}; font-size: 11px; background: transparent; border: none; "
        f"font-family: {tok.FONT_APP};"
    )


def _field_label_qss() -> str:
    return (
        f"color: #8a8a8a; font-size: 13px; font-weight: bold; background: transparent; "
        f"border: none; font-family: {tok.FONT_APP};"
    )


def _section_qss() -> str:
    return (
        f"color: {tok.TEXT_TITLE}; font-size: 14px; font-weight: bold; "
        f"background: transparent; border: none; font-family: {tok.FONT_APP};"
    )


def _ta_pixmap(kind: str, size: int = 14, color: str = "#d8d8d8") -> QPixmap:
    """Paint a crisp 2x-DPR monochrome vector icon for Trim Advanced controls."""
    dpr = 2.0
    px = max(1, int(round(size * dpr)))
    img = QImage(px, px, QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale((px / 16.0), (px / 16.0))
    pen = QPen(
        QColor(color),
        1.5,
        Qt.PenStyle.SolidLine,
        Qt.PenCapStyle.RoundCap,
        Qt.PenJoinStyle.RoundJoin,
    )
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)

    if kind == "clock":
        p.drawEllipse(QRectF(2.2, 2.2, 11.6, 11.6))
        p.drawLine(QPointF(8.0, 4.7), QPointF(8.0, 8.0))
        p.drawLine(QPointF(8.0, 8.0), QPointF(10.6, 9.6))
    elif kind == "playhead":
        p.drawLine(QPointF(3.0, 3.0), QPointF(3.0, 13.0))
        p.drawLine(QPointF(6.0, 8.0), QPointF(13.0, 8.0))
        p.drawLine(QPointF(10.2, 5.2), QPointF(13.0, 8.0))
        p.drawLine(QPointF(10.2, 10.8), QPointF(13.0, 8.0))
    elif kind == "undo":
        path = QPainterPath(QPointF(3.5, 6.8))
        path.lineTo(10.2, 6.8)
        path.cubicTo(13.2, 6.8, 13.2, 12.2, 9.8, 12.2)
        path.lineTo(6.2, 12.2)
        p.drawPath(path)
        p.drawLine(QPointF(6.2, 4.0), QPointF(3.4, 6.8))
        p.drawLine(QPointF(6.2, 9.6), QPointF(3.4, 6.8))
    elif kind == "redo":
        path = QPainterPath(QPointF(12.5, 6.8))
        path.lineTo(5.8, 6.8)
        path.cubicTo(2.8, 6.8, 2.8, 12.2, 6.2, 12.2)
        path.lineTo(9.8, 12.2)
        p.drawPath(path)
        p.drawLine(QPointF(9.8, 4.0), QPointF(12.6, 6.8))
        p.drawLine(QPointF(9.8, 9.6), QPointF(12.6, 6.8))
    elif kind == "scissors":
        p.drawEllipse(QRectF(2.0, 2.4, 3.8, 3.8))
        p.drawEllipse(QRectF(2.0, 9.8, 3.8, 3.8))
        p.drawLine(QPointF(5.5, 5.6), QPointF(13.4, 12.4))
        p.drawLine(QPointF(5.5, 10.4), QPointF(13.4, 3.6))
    elif kind == "jump_start":
        p.drawLine(QPointF(3.0, 3.2), QPointF(3.0, 12.8))
        p.drawLine(QPointF(5.8, 8.0), QPointF(12.8, 8.0))
        p.drawLine(QPointF(10.0, 5.2), QPointF(12.8, 8.0))
        p.drawLine(QPointF(10.0, 10.8), QPointF(12.8, 8.0))
    elif kind == "repeat":
        p.drawLine(QPointF(3.2, 5.2), QPointF(12.4, 5.2))
        p.drawLine(QPointF(10.2, 3.0), QPointF(12.6, 5.2))
        p.drawLine(QPointF(10.2, 7.4), QPointF(12.6, 5.2))
        p.drawLine(QPointF(12.8, 10.8), QPointF(3.6, 10.8))
        p.drawLine(QPointF(5.8, 8.6), QPointF(3.4, 10.8))
        p.drawLine(QPointF(5.8, 13.0), QPointF(3.4, 10.8))
    elif kind == "trash":
        p.drawLine(QPointF(2.8, 4.4), QPointF(13.2, 4.4))
        p.drawLine(QPointF(6.0, 2.5), QPointF(10.0, 2.5))
        p.drawRoundedRect(QRectF(4.2, 4.6, 7.6, 8.8), 1.3, 1.3)
        p.drawLine(QPointF(6.6, 6.8), QPointF(6.6, 11.4))
        p.drawLine(QPointF(9.4, 6.8), QPointF(9.4, 11.4))
    elif kind == "sequence":
        p.drawRoundedRect(QRectF(2.0, 3.0, 12.0, 10.0), 1.6, 1.6)
        p.drawLine(QPointF(5.0, 3.0), QPointF(5.0, 13.0))
        p.drawLine(QPointF(11.0, 3.0), QPointF(11.0, 13.0))
        p.drawLine(QPointF(2.0, 6.3), QPointF(5.0, 6.3))
        p.drawLine(QPointF(2.0, 9.7), QPointF(5.0, 9.7))
        p.drawLine(QPointF(11.0, 6.3), QPointF(14.0, 6.3))
        p.drawLine(QPointF(11.0, 9.7), QPointF(14.0, 9.7))
    elif kind == "left":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        poly = QPolygonF([QPointF(10.8, 3.4), QPointF(4.6, 8.0), QPointF(10.8, 12.6)])
        p.drawPolygon(poly)
    elif kind == "right":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        poly = QPolygonF([QPointF(5.2, 3.4), QPointF(11.4, 8.0), QPointF(5.2, 12.6)])
        p.drawPolygon(poly)
    elif kind == "reset":
        p.drawArc(QRectF(3.0, 3.0, 10.0, 10.0), 60 * 16, 260 * 16)
        p.drawLine(QPointF(5.0, 2.8), QPointF(3.4, 6.0))
        p.drawLine(QPointF(6.8, 6.0), QPointF(3.4, 6.0))

    p.end()
    pix = QPixmap.fromImage(img)
    pix.setDevicePixelRatio(dpr)
    return pix


def _ta_icon(kind: str, size: int = 14, color: str = "#d8d8d8") -> QIcon:
    key = (kind, int(size), color)
    icon = _TA_ICON_CACHE.get(key)
    if icon is None:
        icon = QIcon(_ta_pixmap(kind, size, color))
        _TA_ICON_CACHE[key] = icon
    return icon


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
    """Timecode field matching Preset name chrome with centered leading clock icon."""

    escape_pressed = Signal()

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._clock_size = 15
        self._clock_gap = 10
        self._clock_pix = _ta_pixmap("clock", self._clock_size, "#909090")
        self.setTextMargins(self._clock_size + self._clock_gap - 2, 0, 0, 0)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        x = 1 + self._clock_gap
        y = (self.height() - self._clock_size) / 2.0
        painter.drawPixmap(QPointF(float(x), y), self._clock_pix)
        painter.end()

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            event.accept()
            return
        super().keyPressEvent(event)


class _SequenceListWidget(QListWidget):
    """Wrapping chip list that recomputes 6-per-row widths on resize/scrollbar change."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._bound_vbar = None
        self.bind_scrollbar_relayout()

    def bind_scrollbar_relayout(self) -> None:
        vbar = self.verticalScrollBar()
        if vbar is None or vbar is self._bound_vbar:
            return
        self._bound_vbar = vbar
        vbar.rangeChanged.connect(lambda _lo, _hi: self.scheduleDelayedItemsLayout())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.scheduleDelayedItemsLayout()


class _SequenceChipDelegate(QStyledItemDelegate):
    """Paint 2-line Sequence Rendering chips: dot + ``Trim #N`` over time/duration."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._title_font = tok.ui_qfont(pixel_size=13, weight=QFont.Weight.Bold)
        self._meta_font = tok.ui_qfont(pixel_size=12, weight=QFont.Weight.Normal)

    def sizeHint(self, option, index) -> QSize:
        del option
        title = str(index.data(_SEQ_ROLE_TITLE) or "")
        meta = str(index.data(_SEQ_ROLE_META) or "")
        fm_title = QFontMetrics(self._title_font)
        fm_meta = QFontMetrics(self._meta_font)
        top_w = _SEQ_DOT_PX + 7 + fm_title.horizontalAdvance(title)
        bot_w = fm_meta.horizontalAdvance(meta)
        content_w = max(_SEQ_CHIP_MIN_W, max(top_w, bot_w) + 22)

        owner = self.parent()
        if isinstance(owner, QListWidget) and owner.viewport().width() > 0:
            spacing = owner.spacing()
            vp_w = owner.viewport().width()
            slot_w = (vp_w - 2) // _SEQ_CHIPS_PER_ROW
            target_w = max(_SEQ_CHIP_MIN_W, min(_SEQ_CHIP_MAX_W, slot_w - 2 * spacing))
            min_fit_w = _SEQ_CHIPS_PER_ROW * (_SEQ_CHIP_MIN_W + 2 * spacing) + 2
            if vp_w >= min_fit_w:
                width = target_w
            else:
                width = max(_SEQ_CHIP_MIN_W, content_w)
        else:
            width = content_w
        return QSize(width, _SEQ_CHIP_H)

    def paint(self, painter: QPainter, option, index) -> None:
        p = ut.active_palette()
        state = option.state
        selected = bool(state & QStyle.StateFlag.State_Selected)
        hovered = bool(state & QStyle.StateFlag.State_MouseOver)

        rect = QRectF(option.rect).adjusted(1.0, 1.0, -1.0, -1.0)
        if selected:
            fill = accent_qcolor(QColor("#3a2e54"))
            border = accent_qcolor(QColor("#b29ae7"))
            border_w = 2.0
            meta_color = QColor("#e2d9f3")
        elif hovered:
            fill = QColor(p.button_secondary_hover_bg)
            border = accent_qcolor(QColor("#6b5a8e"))
            border_w = 1.0
            meta_color = QColor("#bcbcbc")
        else:
            fill = QColor(p.button_secondary_bg)
            border = QColor(p.border_default)
            border_w = 1.0
            meta_color = QColor("#a8a8a8")

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.setBrush(fill)
        painter.setPen(QPen(border, border_w))
        painter.drawRoundedRect(rect, 10.0, 10.0)

        title = str(index.data(_SEQ_ROLE_TITLE) or "")
        meta = str(index.data(_SEQ_ROLE_META) or "")
        dot_color = QColor(str(index.data(_SEQ_ROLE_COLOR) or "#ffcc00"))
        if not dot_color.isValid():
            dot_color = QColor("#ffcc00")

        left_x = rect.left() + 11.0
        top_w = max(0.0, rect.width() - (11.0 + _SEQ_DOT_PX + 7.0 + 10.0))
        bot_w = max(0.0, rect.width() - 21.0)
        top_row_rect = QRectF(left_x + _SEQ_DOT_PX + 7.0, rect.top() + 7.0, top_w, 18)
        bot_row_rect = QRectF(left_x, rect.top() + 27.0, bot_w, 17)

        dot_y = top_row_rect.center().y() - _SEQ_DOT_PX / 2.0
        painter.setPen(QPen(QColor(255, 255, 255, 70), 1.0))
        painter.setBrush(dot_color)
        painter.drawEllipse(QRectF(left_x, dot_y, _SEQ_DOT_PX, _SEQ_DOT_PX))

        painter.setFont(self._title_font)
        painter.setPen(QColor("#ffffff"))
        elided_title = QFontMetrics(self._title_font).elidedText(
            title, Qt.TextElideMode.ElideRight, int(top_w)
        )
        painter.drawText(
            top_row_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_title,
        )

        painter.setFont(self._meta_font)
        painter.setPen(meta_color)
        elided_meta = QFontMetrics(self._meta_font).elidedText(
            meta, Qt.TextElideMode.ElideRight, int(bot_w)
        )
        painter.drawText(
            bot_row_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_meta,
        )
        painter.restore()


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
        self._canvas_repeat_connected = None
        self._seq_rendered: (
            tuple[tuple[str, ...], tuple[tuple[str, int, int, str], ...], str] | None
        ) = None

        self.setModal(False)
        self.setWindowModality(Qt.WindowModality.NonModal)
        self.setMinimumSize(980, 610)
        self.resize(1060, 650)

        root = self.content_layout
        root.setSpacing(12)

        self._build_header(root)
        self._build_body(root)
        self._build_sequence_panel(root)
        self._build_footer(root)

        self._apply_trim_form_chrome()
        self._connect_controller()
        self._sync_from_controller(self._controller.snapshot, force_fields=True)

    def _prepare_geometry_before_map(self) -> None:
        """Polish children and activate layouts before first map so SR never shifts."""
        super()._prepare_geometry_before_map()
        for child in self.findChildren(QWidget):
            child.ensurePolished()
        if hasattr(self, "_btn_start_playhead") and hasattr(self, "_start_edit"):
            btn_h = max(34, self._btn_start_playhead.sizeHint().height())
            self._start_edit.setFixedHeight(btn_h)
            self._end_edit.setFixedHeight(btn_h)
        for widget in (
            getattr(self, "_seq_pro_body", None),
            getattr(self, "_seq_frame", None),
            getattr(self, "_segments_card", None),
            getattr(self, "_editor_card", None),
            self,
        ):
            if widget is not None and widget.layout() is not None:
                widget.layout().activate()
        if hasattr(self, "_seq_list"):
            self._seq_list.doItemsLayout()
        self._center_on_parent()

    # -- UI construction ------------------------------------------------------

    def _build_header(self, root: QVBoxLayout) -> None:
        from steempeg.ui.icon_assets import load_pixmap

        header = QHBoxLayout()
        header.setContentsMargins(0, 0, 0, 0)
        header.setSpacing(10)

        icon_lbl = QLabel()
        pix = load_pixmap("trimadvanced.png", 22)
        if pix.isNull():
            raw = get_resource_path("trimadvanced.png")
            if os.path.isfile(raw):
                pix = square_fit_pixmap(QPixmap(raw), 22, dpr=1.0)
        apply_square_icon(icon_lbl, pix, 24)
        icon_lbl.setStyleSheet("background: transparent;")
        header.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

        title = QLabel("Trim Advanced")
        title.setStyleSheet(
            f"color: {tok.TEXT_TITLE}; font-family: {tok.FONT_APP}; "
            "font-size: 18px; font-weight: bold; background: transparent;"
        )
        header.addWidget(title, 0, Qt.AlignmentFlag.AlignVCenter)
        header.addStretch(1)
        root.addLayout(header)

    def _build_body(self, root: QVBoxLayout) -> None:
        columns = QHBoxLayout()
        columns.setSpacing(12)

        self._segments_card = QFrame()
        self._segments_card.setObjectName("trimSegmentsCard")
        left = QVBoxLayout(self._segments_card)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(0)

        self._segments_header = QFrame()
        self._segments_header.setObjectName("trimSegmentsHeader")
        seg_head_lay = QHBoxLayout(self._segments_header)
        seg_head_lay.setContentsMargins(16, 11, 16, 11)
        seg_head_lay.setSpacing(8)
        self._lbl_segments_title = QLabel("Segments")
        self._lbl_segments_title.setStyleSheet(
            f"color: {tok.TEXT_TITLE}; font-size: 15px; font-weight: bold; "
            f"background: transparent; border: none; font-family: {tok.FONT_APP};"
        )
        seg_head_lay.addWidget(self._lbl_segments_title, 0, Qt.AlignmentFlag.AlignVCenter)
        seg_head_lay.addStretch(1)
        left.addWidget(self._segments_header)

        self._table = QTableWidget(0, 5)
        self._table.setObjectName("trimSegmentTable")
        self._table.setHorizontalHeaderLabels(["#", "Start", "End", "Duration", "Actions"])
        for col, align in (
            (_COL_SEG, Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            (_COL_START, Qt.AlignmentFlag.AlignCenter),
            (_COL_END, Qt.AlignmentFlag.AlignCenter),
            (_COL_DUR, Qt.AlignmentFlag.AlignCenter),
            (_COL_ACT, Qt.AlignmentFlag.AlignCenter),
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
        self._table.setMinimumHeight(176)

        hdr = self._table.horizontalHeader()
        hdr.setSectionsClickable(False)
        hdr.setStretchLastSection(False)
        hdr.setSectionResizeMode(_COL_SEG, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(_COL_SEG, 98)
        hdr.setSectionResizeMode(_COL_START, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_END, QHeaderView.ResizeMode.Stretch)
        hdr.setSectionResizeMode(_COL_DUR, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(_COL_DUR, 96)
        hdr.setSectionResizeMode(_COL_ACT, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(_COL_ACT, 70)

        self._table.itemSelectionChanged.connect(self._on_table_selection_changed)
        self._table.itemDoubleClicked.connect(self._on_table_double_clicked)
        left.addWidget(self._table, 1)

        self._segments_footer = QFrame()
        self._segments_footer.setObjectName("trimSegmentsFooter")
        left_btns = QHBoxLayout(self._segments_footer)
        left_btns.setContentsMargins(14, 10, 14, 10)
        left_btns.setSpacing(8)
        self._btn_add = QPushButton("+ Add Trim")
        self._btn_add.setObjectName("trimAddAction")
        self._btn_add.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add.clicked.connect(self._on_add_trim)

        self._btn_undo = QPushButton("Undo")
        self._btn_undo.setIcon(_ta_icon("undo", 15))
        self._btn_undo.setIconSize(QSize(15, 15))
        self._btn_undo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_undo.setToolTip("Undo last trim change (Ctrl+Z)")
        self._btn_undo.clicked.connect(self._on_undo)

        self._btn_redo = QPushButton("Redo")
        self._btn_redo.setIcon(_ta_icon("redo", 15))
        self._btn_redo.setIconSize(QSize(15, 15))
        self._btn_redo.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_redo.setToolTip("Redo trim change (Ctrl+Y)")
        self._btn_redo.clicked.connect(self._on_redo)

        left_btns.addWidget(self._btn_add)
        left_btns.addStretch(1)
        left_btns.addWidget(self._btn_undo)
        left_btns.addWidget(self._btn_redo)
        left.addWidget(self._segments_footer)

        columns.addWidget(self._segments_card, 6)

        self._editor_card = QFrame()
        self._editor_card.setObjectName("trimEditorCard")
        right = QVBoxLayout(self._editor_card)
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        self._right_stack = QStackedWidget()
        self._right_stack.setStyleSheet("background: transparent; border: none;")

        empty_page = QWidget()
        empty_page.setStyleSheet("background: transparent; border: none;")
        empty_lay = QVBoxLayout(empty_page)
        empty_lay.setContentsMargins(12, 12, 12, 12)
        empty_lay.setSpacing(10)
        empty_lay.addStretch(1)
        self._lbl_empty = QLabel("No active trim ranges")
        self._lbl_empty.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._lbl_empty.setStyleSheet(_hint_qss())
        empty_lay.addWidget(self._lbl_empty)
        self._btn_create_empty = QPushButton("+ Create Trim")
        self._btn_create_empty.setObjectName("trimAddAction")
        self._btn_create_empty.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_create_empty.clicked.connect(self._on_add_trim)
        empty_lay.addWidget(self._btn_create_empty, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_lay.addStretch(1)

        editor_page = QWidget()
        editor_page.setStyleSheet("background: transparent; border: none;")
        ed = QVBoxLayout(editor_page)
        ed.setContentsMargins(0, 0, 0, 0)
        ed.setSpacing(0)

        self._editor_header = QFrame()
        self._editor_header.setObjectName("trimEditorHeader")
        ed_head = QHBoxLayout(self._editor_header)
        ed_head.setContentsMargins(16, 11, 16, 11)
        ed_head.setSpacing(8)
        self._ed_swatch = QLabel()
        self._ed_swatch.setFixedSize(_SWATCH_HEAD_PX, _SWATCH_HEAD_PX)
        self._ed_swatch.setStyleSheet("background: transparent; border: none;")
        self._ed_title = QLabel("Trim #1")
        self._ed_title.setStyleSheet(
            f"color: {tok.TEXT_TITLE}; font-size: 15px; font-weight: bold; "
            f"background: transparent; border: none; font-family: {tok.FONT_APP};"
        )
        ed_head.addWidget(self._ed_swatch, 0, Qt.AlignmentFlag.AlignVCenter)
        ed_head.addWidget(self._ed_title, 0, Qt.AlignmentFlag.AlignVCenter)
        ed_head.addStretch(1)
        ed.addWidget(self._editor_header)

        self._editor_body = QWidget()
        self._editor_body.setObjectName("trimEditorBody")
        self._editor_body.setStyleSheet("background: transparent; border: none;")
        ed_body = QVBoxLayout(self._editor_body)
        ed_body.setContentsMargins(16, 12, 16, 12)
        ed_body.setSpacing(12)

        start_group = QVBoxLayout()
        start_group.setContentsMargins(0, 0, 0, 0)
        start_group.setSpacing(4)
        lbl_start = QLabel("Start")
        lbl_start.setStyleSheet(_field_label_qss())
        start_group.addWidget(lbl_start)
        start_row = QHBoxLayout()
        start_row.setSpacing(8)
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
        self._btn_start_playhead.setIcon(_ta_icon("playhead", 15))
        self._btn_start_playhead.setIconSize(QSize(15, 15))
        self._btn_start_playhead.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_start_playhead.setToolTip("Set Start to current playhead")
        self._btn_start_playhead.clicked.connect(self._on_start_playhead)
        start_row.addWidget(self._start_edit, 1)
        start_row.addWidget(self._btn_start_playhead)
        start_group.addLayout(start_row)
        ed_body.addLayout(start_group)

        end_group = QVBoxLayout()
        end_group.setContentsMargins(0, 0, 0, 0)
        end_group.setSpacing(4)
        lbl_end = QLabel("End")
        lbl_end.setStyleSheet(_field_label_qss())
        end_group.addWidget(lbl_end)
        end_row = QHBoxLayout()
        end_row.setSpacing(8)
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
        self._btn_end_playhead.setIcon(_ta_icon("playhead", 15))
        self._btn_end_playhead.setIconSize(QSize(15, 15))
        self._btn_end_playhead.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_end_playhead.setToolTip("Set End to current playhead")
        self._btn_end_playhead.clicked.connect(self._on_end_playhead)
        end_row.addWidget(self._end_edit, 1)
        end_row.addWidget(self._btn_end_playhead)
        end_group.addLayout(end_row)
        ed_body.addLayout(end_group)

        self._lbl_validation = QLabel("")
        self._lbl_validation.setWordWrap(True)
        self._lbl_validation.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self._set_validation_message("")
        ed_body.addWidget(self._lbl_validation)

        ed_body.addStretch(1)
        ed.addWidget(self._editor_body, 1)

        self._editor_footer = QFrame()
        self._editor_footer.setObjectName("trimEditorFooter")
        actions = QHBoxLayout(self._editor_footer)
        actions.setContentsMargins(14, 10, 14, 10)
        actions.setSpacing(8)
        self._btn_split = QPushButton("Split")
        self._btn_split.setIcon(_ta_icon("scissors", 15))
        self._btn_split.setIconSize(QSize(15, 15))
        self._btn_split.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_split.setToolTip("Split segment at playhead (or midpoint)")
        self._btn_split.clicked.connect(self._on_split_segment)

        self._btn_jump = QPushButton("Jump to Start")
        self._btn_jump.setIcon(_ta_icon("jump_start", 15))
        self._btn_jump.setIconSize(QSize(15, 15))
        self._btn_jump.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_jump.clicked.connect(self._on_jump_to_start)

        self._btn_repeat_seg = QPushButton("Repeat")
        self._btn_repeat_seg.setObjectName("trimRepeatAction")
        self._btn_repeat_seg.setIcon(_ta_icon("repeat", 15))
        self._btn_repeat_seg.setIconSize(QSize(15, 15))
        self._btn_repeat_seg.setCheckable(True)
        self._btn_repeat_seg.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_repeat_seg.setToolTip("Loop only this Trim segment during playback")
        self._btn_repeat_seg.clicked.connect(self._on_toggle_repeat_segment)

        self._btn_remove = QPushButton("Remove Trim")
        self._btn_remove.setObjectName("trimDangerAction")
        self._btn_remove.setIcon(_ta_icon("trash", 15, "#f87171"))
        self._btn_remove.setIconSize(QSize(15, 15))
        self._btn_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_remove.clicked.connect(self._on_remove_segment)

        actions.addWidget(self._btn_split)
        actions.addWidget(self._btn_jump)
        actions.addWidget(self._btn_repeat_seg)
        actions.addWidget(self._btn_remove)
        ed.addWidget(self._editor_footer)

        self._right_stack.addWidget(empty_page)
        self._right_stack.addWidget(editor_page)
        right.addWidget(self._right_stack, 1)

        columns.addWidget(self._editor_card, 5)
        root.addLayout(columns, 1)

    def _build_sequence_panel(self, root: QVBoxLayout) -> None:
        from steempeg.ui.render_pro_controls import pro_enabled

        self._seq_frame = QFrame()
        self._seq_frame.setObjectName("trimSequencePanel")
        seq_lay = QVBoxLayout(self._seq_frame)
        seq_lay.setContentsMargins(16, 12, 16, 12)
        seq_lay.setSpacing(10)

        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.setSpacing(8)
        seq_icon = QLabel()
        seq_icon.setFixedSize(18, 18)
        seq_icon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        seq_icon.setStyleSheet("background: transparent; border: none;")
        seq_icon.setPixmap(_ta_pixmap("sequence", 18, "#e0e0e0"))
        head.addWidget(seq_icon, 0, Qt.AlignmentFlag.AlignVCenter)

        lbl_seq = QLabel("Sequence Rendering")
        lbl_seq.setStyleSheet(
            f"color: {tok.TEXT_TITLE}; font-size: 16px; font-weight: bold; "
            f"background: transparent; border: none; font-family: {tok.FONT_APP};"
        )
        head.addWidget(lbl_seq, 0, Qt.AlignmentFlag.AlignVCenter)

        self._seq_pro_badge = ProBadge(size="splash")
        head.addWidget(self._seq_pro_badge, 0, Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)

        self._lbl_seq_export = QLabel("Export")
        self._lbl_seq_export.setStyleSheet(
            f"color: #888888; font-weight: bold; font-family: {tok.FONT_APP}; "
            "font-size: 13px; background: transparent; border: none;"
        )
        head.addWidget(self._lbl_seq_export, 0, Qt.AlignmentFlag.AlignVCenter)

        self._combo_export_mode = QComboBox()
        self._combo_export_mode.setCursor(Qt.CursorShape.PointingHandCursor)
        self._combo_export_mode.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self._combo_export_mode.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self._combo_export_mode.addItem("Joined (1 video)", EXPORT_MODE_JOINED)
        self._combo_export_mode.addItem("Separate clips", EXPORT_MODE_SEPARATE)
        self._combo_export_mode.setFont(
            tok.pin_ui_font(
                self._combo_export_mode.font(), pixel_size=13, weight=QFont.Weight.Bold
            )
        )
        install_wide_contents_combo_popup(self._combo_export_mode)
        self._combo_export_mode.currentIndexChanged.connect(self._on_export_mode_changed)
        head.addWidget(self._combo_export_mode, 0, Qt.AlignmentFlag.AlignVCenter)
        seq_lay.addLayout(head)

        self._seq_pro_body = QWidget()
        self._seq_pro_body.setStyleSheet("background: transparent; border: none;")
        body_lay = QVBoxLayout(self._seq_pro_body)
        body_lay.setContentsMargins(0, 0, 0, 0)
        body_lay.setSpacing(10)

        self._seq_list = _SequenceListWidget()
        self._seq_list.setObjectName("trimSequenceList")
        self._seq_list.setFixedHeight(76)
        self._seq_list.setFlow(QListWidget.Flow.LeftToRight)
        self._seq_list.setWrapping(True)
        self._seq_list.setResizeMode(QListWidget.ResizeMode.Adjust)
        self._seq_list.setSpacing(4)
        self._seq_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._seq_list.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self._seq_list.setMouseTracking(True)
        self._seq_list.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self._seq_list.setItemDelegate(_SequenceChipDelegate(self._seq_list))
        self._seq_list.itemSelectionChanged.connect(self._sync_sequence_buttons)
        self._seq_list.itemDoubleClicked.connect(self._on_seq_item_double_clicked)
        body_lay.addWidget(self._seq_list)

        seq_btns = QHBoxLayout()
        seq_btns.setSpacing(8)
        self._btn_seq_left = QPushButton("Move Left")
        self._btn_seq_left.setIcon(_ta_icon("left", 13))
        self._btn_seq_left.setIconSize(QSize(13, 13))
        self._btn_seq_left.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_left.setToolTip("Move selected step earlier")
        self._btn_seq_left.clicked.connect(lambda: self._on_seq_move(-1))

        self._btn_seq_right = QPushButton("Move Right")
        self._btn_seq_right.setIcon(_ta_icon("right", 13))
        self._btn_seq_right.setIconSize(QSize(13, 13))
        self._btn_seq_right.setLayoutDirection(Qt.LayoutDirection.RightToLeft)
        self._btn_seq_right.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_right.setToolTip("Move selected step later")
        self._btn_seq_right.clicked.connect(lambda: self._on_seq_move(1))

        self._btn_seq_repeat = QPushButton("+ Repeat Step")
        self._btn_seq_repeat.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_repeat.setToolTip("Duplicate selected step right after itself")
        self._btn_seq_repeat.clicked.connect(self._on_seq_duplicate)

        self._btn_seq_add_active = QPushButton("+ Add Active")
        self._btn_seq_add_active.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_add_active.setToolTip("Append the active Trim segment to the sequence")
        self._btn_seq_add_active.clicked.connect(self._on_seq_append_active)

        self._btn_seq_remove = QPushButton("Remove Step")
        self._btn_seq_remove.setIcon(_ta_icon("trash", 15))
        self._btn_seq_remove.setIconSize(QSize(15, 15))
        self._btn_seq_remove.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_remove.setToolTip("Remove selected step from the render sequence")
        self._btn_seq_remove.clicked.connect(self._on_seq_remove)

        self._btn_seq_reset = QPushButton("Reset Order")
        self._btn_seq_reset.setIcon(_ta_icon("reset", 15))
        self._btn_seq_reset.setIconSize(QSize(15, 15))
        self._btn_seq_reset.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_seq_reset.setToolTip("Reset sequence to timeline order")
        self._btn_seq_reset.clicked.connect(self._on_seq_reset)

        for btn in (
            self._btn_seq_left,
            self._btn_seq_right,
            self._btn_seq_repeat,
            self._btn_seq_add_active,
            self._btn_seq_remove,
        ):
            seq_btns.addWidget(btn)
        seq_btns.addStretch(1)
        seq_btns.addWidget(self._btn_seq_reset)
        body_lay.addLayout(seq_btns)
        seq_lay.addWidget(self._seq_pro_body)

        self._lbl_seq_locked = QLabel(
            "Enable Steempeg PRO in Settings → Advanced to reorder/repeat Trim "
            "segments or export as separate clips."
        )
        self._lbl_seq_locked.setWordWrap(True)
        self._lbl_seq_locked.setStyleSheet(_hint_qss())
        seq_lay.addWidget(self._lbl_seq_locked)

        is_pro = bool(pro_enabled(self._app)) if self._app is not None else False
        self._apply_sequence_pro_visibility(is_pro)
        root.addWidget(self._seq_frame)

    def _apply_sequence_pro_visibility(self, is_pro: bool) -> None:
        self._seq_pro_body.setVisible(is_pro)
        self._lbl_seq_export.setVisible(is_pro)
        self._combo_export_mode.setVisible(is_pro)
        self._lbl_seq_locked.setVisible(not is_pro)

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
        self._btn_close.setObjectName("trimFooterPrimary")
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
        from steempeg.ui.library.library_styles import (
            LIBRARY_SCROLLBAR_VERTICAL,
            install_library_vertical_scrollbar,
        )
        from steempeg.ui.window_chrome import _TrafficLight

        p = ut.active_palette()
        card_divider = "#3a3a3a" if p.name == ut.UI_THEME_DEFAULT else p.button_secondary_border
        table_body_bg = "#252525" if p.name == ut.UI_THEME_DEFAULT else p.bg_clip_card_plate
        table_header_bg = ut.neo_settings_panel_background()
        field_qss = ut.presets_line_edit_stylesheet()
        host_qss = ut.marker_settings_list_host_stylesheet()
        secondary = ut.dash_secondary_button_stylesheet(font=13, radius=8, pad="8px 16px")
        repeat_qss = (
            secondary
            + " QPushButton:checked {"
            " background-color: #3a2e54; border: 2px solid #b29ae7; color: #f0ecff; }"
            " QPushButton:checked:hover {"
            " background-color: #4a3d66; border: 2px solid #c4b5e8; }"
        )
        add_qss = (
            f"QPushButton {{ background-color: #292236; color: #f0ecff;"
            f" border: 2px solid #6b5a8e; border-radius: 8px; padding: 8px 16px;"
            f" font-family: {tok.FONT_APP}; font-size: 13px; font-weight: bold;"
            " outline: none; }"
            " QPushButton:hover { background-color: #3a324a; border: 2px solid #b29ae7; }"
            " QPushButton:pressed { background-color: #221c2e; border: 2px solid #8e7cc3; }"
            f" QPushButton:disabled {{ background-color: {p.button_disabled_bg};"
            f" color: #555555; border: 2px solid {p.button_disabled_border}; }}"
        )
        danger_card_qss = (
            f"QPushButton {{ background-color: #3a1d1d; color: #ffcccc;"
            f" border: 2px solid #7a3535; border-radius: 8px; padding: 8px 16px;"
            f" font-family: {tok.FONT_APP}; font-size: 13px; font-weight: bold;"
            " outline: none; }"
            " QPushButton:hover { background-color: #522626; border: 2px solid #9a4545;"
            " color: #ffffff; }"
            " QPushButton:pressed { background-color: #2c1616; border: 2px solid #7a3535; }"
            f" QPushButton:disabled {{ background-color: {p.button_disabled_bg};"
            f" color: #555555; border: 2px solid {p.button_disabled_border}; }}"
        )
        row_del_qss = (
            "QPushButton#trimRowDeleteBtn { background: transparent; border: none;"
            " border-radius: 5px; padding: 0px; }"
            " QPushButton#trimRowDeleteBtn:hover { background-color: #4a2525;"
            " border: 1px solid #7a3535; }"
            " QPushButton#trimRowDeleteBtn:pressed { background-color: #3a1d1d; }"
        )
        about_primary = ut.about_accent_button_stylesheet() + " QPushButton { font-size: 13px; }"
        about_danger = ut.about_danger_button_stylesheet() + " QPushButton { font-size: 13px; }"

        for card, obj_name in (
            (getattr(self, "_segments_card", None), "trimSegmentsCard"),
            (getattr(self, "_editor_card", None), "trimEditorCard"),
            (getattr(self, "_seq_frame", None), "trimSequencePanel"),
        ):
            if card is not None:
                ut.set_stylesheet_if_changed(
                    card,
                    ut.render_settings_plate_stylesheet(radius=12, object_name=obj_name),
                )

        for header_frame, obj_name in (
            (getattr(self, "_segments_header", None), "trimSegmentsHeader"),
            (getattr(self, "_editor_header", None), "trimEditorHeader"),
        ):
            if header_frame is not None:
                ut.set_stylesheet_if_changed(
                    header_frame,
                    f"QFrame#{obj_name} {{ background: transparent; border: none;"
                    f" border-bottom: 1px solid {card_divider}; }}",
                )

        for footer_frame, obj_name in (
            (getattr(self, "_segments_footer", None), "trimSegmentsFooter"),
            (getattr(self, "_editor_footer", None), "trimEditorFooter"),
        ):
            if footer_frame is not None:
                ut.set_stylesheet_if_changed(
                    footer_frame,
                    f"QFrame#{obj_name} {{ background: transparent; border: none;"
                    f" border-top: 1px solid {card_divider}; }}",
                )

        table_qss = host_qss + (
            f"\nQTableWidget#trimSegmentTable {{"
            f" background-color: {table_body_bg}; border: none; border-radius: 0px; }}"
            f"\nQTableWidget#trimSegmentTable QHeaderView {{"
            f" background-color: {table_header_bg}; border: none; }}"
            f"\nQTableWidget#trimSegmentTable QHeaderView::section {{"
            f" background-color: {table_header_bg}; color: #e0e0e0; padding: 7px 8px;"
            f" border: none; border-bottom: 1px solid {card_divider};"
            f" font-family: {tok.FONT_APP}; font-size: 13px; font-weight: bold; }}"
            f"\nQTableWidget#trimSegmentTable QTableCornerButton::section {{"
            f" background-color: {table_header_bg}; border: none; }}"
        )
        ut.set_stylesheet_if_changed(self._table, table_qss)
        install_library_vertical_scrollbar(self._table)

        if hasattr(self, "_seq_list"):
            seq_bg = "#252525" if p.name == ut.UI_THEME_DEFAULT else p.bg_clip_card_plate
            seq_qss = (
                f"QListWidget#trimSequenceList {{ background-color: {seq_bg};"
                f" border: 1px solid {p.border_card}; border-radius: 10px;"
                " padding: 6px; outline: none; }"
                " QListWidget#trimSequenceList::item {"
                " background: transparent; border: none; padding: 0px; margin: 0px; }"
                + LIBRARY_SCROLLBAR_VERTICAL
            )
            ut.set_stylesheet_if_changed(self._seq_list, seq_qss)
            install_library_vertical_scrollbar(self._seq_list)
            if isinstance(self._seq_list, _SequenceListWidget):
                self._seq_list.bind_scrollbar_relayout()

        if hasattr(self, "_combo_export_mode"):
            ut.set_stylesheet_if_changed(
                self._combo_export_mode,
                compact_combo_stylesheet(settings_popup=True),
            )
            apply_dark_combo_popup(self._combo_export_mode)

        for edit in (self._start_edit, self._end_edit):
            ut.set_stylesheet_if_changed(edit, field_qss)

        for btn in self.findChildren(QPushButton):
            if isinstance(btn, _TrafficLight):
                btn.update()
                continue
            name = (btn.objectName() or "").strip()
            if name == "trimFooterPrimary":
                ut.set_stylesheet_if_changed(btn, about_primary)
            elif name == "trimFooterDanger":
                ut.set_stylesheet_if_changed(btn, about_danger)
            elif name == "trimAddAction":
                ut.set_stylesheet_if_changed(btn, add_qss)
            elif name == "trimDangerAction":
                ut.set_stylesheet_if_changed(btn, danger_card_qss)
            elif name == "trimRepeatAction":
                ut.set_stylesheet_if_changed(btn, repeat_qss)
            elif name == "trimRowDeleteBtn":
                ut.set_stylesheet_if_changed(btn, row_del_qss)
            else:
                ut.set_stylesheet_if_changed(btn, secondary)

        btn_h = max(34, self._btn_start_playhead.sizeHint().height())
        for edit in (self._start_edit, self._end_edit):
            edit.setFixedHeight(btn_h)

        badge = getattr(self, "_seq_pro_badge", None)
        if badge is not None:
            badge.update()

    # -- Controller wiring & cleanup ------------------------------------------

    def _connect_controller(self) -> None:
        if self._signals_connected:
            return
        self._controller.state_changed.connect(self._on_controller_state_changed)
        self._controller.active_segment_changed.connect(self._on_active_changed)
        self._controller.history_changed.connect(self._on_history_changed)
        self._controller.duration_changed.connect(self._on_duration_changed)
        canvas = getattr(getattr(self._app, "custom_timeline", None), "canvas", None)
        if canvas is not None and hasattr(canvas, "repeat_changed"):
            try:
                canvas.repeat_changed.connect(self._sync_repeat_button)
                self._canvas_repeat_connected = canvas
            except (RuntimeError, TypeError):
                pass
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
        canvas = self._canvas_repeat_connected
        if canvas is not None:
            try:
                canvas.repeat_changed.disconnect(self._sync_repeat_button)
            except (RuntimeError, TypeError):
                pass
            self._canvas_repeat_connected = None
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
            self._lbl_validation.setVisible(False)
            return
        color = "#f87171" if error else "#fbbf24"
        self._lbl_validation.setText(text)
        self._lbl_validation.setStyleSheet(
            f"color: {color}; font-size: 12px; background: transparent; "
            f"font-family: {tok.FONT_APP};"
        )
        self._lbl_validation.setVisible(True)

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
            self._sync_sequence_panel(snapshot, force_hrs)
            self._sync_summary_and_actions(segs, snapshot, force_hrs)
            self._sync_repeat_button()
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
                    self._install_row_delete_button(row_idx, seg.id)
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
        idx_text = f"Trim #{row_idx + 1}"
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

    def _install_row_delete_button(self, row_idx: int, seg_id: str) -> None:
        host = QWidget()
        host.setStyleSheet("background: transparent; border: none;")
        lay = QHBoxLayout(host)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        lay.setAlignment(Qt.AlignmentFlag.AlignCenter)

        btn = QPushButton()
        btn.setObjectName("trimRowDeleteBtn")
        btn.setFixedSize(24, 24)
        btn.setIcon(_ta_icon("trash", 13, "#f87171"))
        btn.setIconSize(QSize(13, 13))
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setToolTip("Remove this Trim segment")
        btn.setStyleSheet(
            "QPushButton#trimRowDeleteBtn { background: transparent; border: none;"
            " border-radius: 5px; padding: 0px; }"
            " QPushButton#trimRowDeleteBtn:hover { background-color: #4a2525;"
            " border: 1px solid #7a3535; }"
            " QPushButton#trimRowDeleteBtn:pressed { background-color: #3a1d1d; }"
        )
        btn.clicked.connect(lambda _=False, sid=seg_id: self._on_remove_segment_by_id(sid))
        lay.addWidget(btn)
        self._table.setCellWidget(row_idx, _COL_ACT, host)

    def _on_remove_segment_by_id(self, seg_id: str) -> None:
        self._clear_legacy_staging()
        self._controller.remove_segment(seg_id, record_undo=True)
        self._set_validation_message("")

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
        num = idx + 1 if idx >= 0 else 1
        dur_text = format_trim_ms(seg.duration_ms, force_hours=force_hours)
        self._ed_swatch.setPixmap(_swatch_pixmap(seg.color, _SWATCH_HEAD_PX))
        self._ed_title.setText(f"Trim #{num}")
        meta_tip = f"Trim #{num}\nID: {seg.id}\nDuration: {dur_text}"
        self._ed_title.setToolTip(meta_tip)
        self._ed_swatch.setToolTip(meta_tip)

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
        del force_hours
        if snapshot.is_trim_mode and segs:
            self._lbl_segments_title.setText(f"Segments ({len(segs)})")
        else:
            self._lbl_segments_title.setText("Segments")

        has_free = bool(self._controller.free_gaps())
        self._btn_add.setEnabled(has_free)
        self._btn_create_empty.setEnabled(self._controller.duration_ms > 0 and has_free)
        self._btn_undo.setEnabled(self._controller.can_undo)
        self._btn_redo.setEnabled(self._controller.can_redo)
        self._btn_clear_all.setEnabled(snapshot.is_trim_mode)

    def _sync_repeat_button(self) -> None:
        btn = getattr(self, "_btn_repeat_seg", None)
        if btn is None:
            return
        canvas = getattr(getattr(self._app, "custom_timeline", None), "canvas", None)
        seg = self._controller.active_segment
        if canvas is None or seg is None or not self._controller.is_trim_mode:
            with QSignalBlocker(btn):
                btn.setChecked(False)
                btn.setText("Repeat")
            btn.setEnabled(False)
            return
        is_multi = self._controller.is_multi_trim
        repeating_this = bool(canvas.repeat_enabled) and (
            (is_multi and getattr(canvas, "repeat_segment_id", None) == seg.id)
            or (not is_multi)
        )
        btn.setEnabled(True)
        with QSignalBlocker(btn):
            btn.setChecked(repeating_this)
            btn.setText("Stop repeat" if repeating_this else "Repeat")

    def _sync_sequence_panel(self, snapshot: TrimSnapshot, force_hours: bool) -> None:
        from steempeg.ui.render_pro_controls import pro_enabled

        is_pro = bool(pro_enabled(self._app)) if self._app is not None else False
        self._apply_sequence_pro_visibility(is_pro)
        if not is_pro:
            return
        with QSignalBlocker(self._combo_export_mode):
            idx = self._combo_export_mode.findData(snapshot.export_mode)
            if idx >= 0:
                self._combo_export_mode.setCurrentIndex(idx)
        self._combo_export_mode.setEnabled(snapshot.is_trim_mode)

        seg_key = tuple(
            (s.id, s.start_ms, s.end_ms, s.color) for s in snapshot.segments
        )
        state_key = (snapshot.sequence, seg_key, snapshot.export_mode)
        if state_key != self._seq_rendered:
            prev_row = self._seq_list.currentRow()
            with QSignalBlocker(self._seq_list):
                self._seq_list.clear()
                if snapshot.is_trim_mode:
                    by_id = {s.id: (i, s) for i, s in enumerate(snapshot.segments, start=1)}
                    for step, sid in enumerate(snapshot.sequence, start=1):
                        entry = by_id.get(sid)
                        if entry is None:
                            continue
                        seg_num, seg = entry
                        dur_s = f"{seg.duration_ms / 1000.0:.1f}s"
                        start_str = format_trim_ms(seg.start_ms, force_hours=force_hours)
                        title = f"Trim #{seg_num}"
                        meta = f"{start_str} ({dur_s})"
                        item = QListWidgetItem(f"{title} {meta}")
                        item.setData(Qt.ItemDataRole.UserRole, sid)
                        item.setData(_SEQ_ROLE_COLOR, seg.color)
                        item.setData(_SEQ_ROLE_TITLE, title)
                        item.setData(_SEQ_ROLE_META, meta)
                        item.setToolTip(
                            f"Step {step}: Trim #{seg_num} "
                            f"({format_trim_ms(seg.start_ms, force_hours=force_hours)} – "
                            f"{format_trim_ms(seg.end_ms, force_hours=force_hours)})"
                        )
                        self._seq_list.addItem(item)
                    if 0 <= prev_row < self._seq_list.count():
                        self._seq_list.setCurrentRow(prev_row)
                    elif self._seq_list.count() > 0:
                        self._seq_list.setCurrentRow(0)
            self._seq_rendered = state_key
        self._sync_sequence_buttons()

    def _sync_sequence_buttons(self) -> None:
        snap = self._controller.snapshot
        count = self._seq_list.count()
        row = self._seq_list.currentRow()
        has_sel = snap.is_trim_mode and 0 <= row < count
        self._btn_seq_left.setEnabled(has_sel and row > 0)
        self._btn_seq_right.setEnabled(has_sel and row + 1 < count)
        self._btn_seq_repeat.setEnabled(has_sel)
        self._btn_seq_add_active.setEnabled(
            snap.is_trim_mode and self._controller.active_segment_id is not None
        )
        self._btn_seq_remove.setEnabled(has_sel and count > 1)
        self._btn_seq_reset.setEnabled(snap.has_custom_sequence)

    def _on_toggle_repeat_segment(self) -> None:
        canvas = getattr(getattr(self._app, "custom_timeline", None), "canvas", None)
        seg = self._controller.active_segment
        if canvas is None or seg is None or not self._controller.is_trim_mode:
            return
        is_multi = self._controller.is_multi_trim
        repeating_this = bool(canvas.repeat_enabled) and (
            (is_multi and getattr(canvas, "repeat_segment_id", None) == seg.id)
            or (not is_multi)
        )
        if repeating_this:
            canvas.set_repeat_enabled(False)
        elif is_multi:
            canvas.set_repeat_enabled(True, segment_id=seg.id)
        else:
            canvas.set_repeat_enabled(True)
        self._sync_repeat_button()

    def _on_export_mode_changed(self) -> None:
        if self._syncing_from_model:
            return
        mode = str(self._combo_export_mode.currentData() or EXPORT_MODE_JOINED)
        self._clear_legacy_staging()
        self._controller.set_export_mode(mode, record_undo=True)

    def _on_seq_move(self, delta: int) -> None:
        row = self._seq_list.currentRow()
        if row < 0:
            return
        target = row + delta
        self._clear_legacy_staging()
        if self._controller.move_sequence_item(row, delta, record_undo=True):
            if 0 <= target < self._seq_list.count():
                self._seq_list.setCurrentRow(target)

    def _on_seq_duplicate(self) -> None:
        row = self._seq_list.currentRow()
        if row < 0:
            return
        self._clear_legacy_staging()
        if self._controller.duplicate_sequence_item(row, record_undo=True):
            if row + 1 < self._seq_list.count():
                self._seq_list.setCurrentRow(row + 1)

    def _on_seq_append_active(self) -> None:
        active_id = self._controller.active_segment_id
        if not active_id:
            return
        self._clear_legacy_staging()
        if self._controller.append_to_sequence(active_id, record_undo=True):
            if self._seq_list.count() > 0:
                self._seq_list.setCurrentRow(self._seq_list.count() - 1)

    def _on_seq_remove(self) -> None:
        row = self._seq_list.currentRow()
        if row < 0:
            return
        self._clear_legacy_staging()
        if self._controller.remove_sequence_item(row, record_undo=True):
            new_count = self._seq_list.count()
            if new_count > 0:
                self._seq_list.setCurrentRow(min(row, new_count - 1))

    def _on_seq_reset(self) -> None:
        self._clear_legacy_staging()
        self._controller.reset_sequence(record_undo=True)

    def _on_seq_item_double_clicked(self, item: QListWidgetItem) -> None:
        sid = item.data(Qt.ItemDataRole.UserRole)
        seg = self._controller.get_segment(str(sid) if sid else None)
        if seg is not None:
            self._controller.set_active_segment(seg.id)
            self._seek_ms(seg.start_ms)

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
