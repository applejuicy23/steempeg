"""Grid-style cards for the render queue (mirrors library ClipCard layout)."""
from __future__ import annotations

import os

from PySide6.QtCore import Qt, Signal, QMimeData, QPoint
from PySide6.QtGui import QDrag, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QMenu,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.clip_thumbnails import resolve_clip_thumbnail
from steempeg.infra import paths
from steempeg.infra.paths import get_resource_path, get_save_directory
from steempeg.ui.pro_appearance import render_status_color
from steempeg.render.queue import JobStatus, RenderJob
from steempeg.render.queue_display import (
    format_job_datetime_line,
    format_job_output,
    format_job_preset,
    format_job_trim,
    format_job_trim_details,
    job_has_trim,
)
from steempeg.ui.widgets.elided_label import ElidedLabel

from steempeg.ui.queue_card_shared import (
    QUEUE_CARD_BORDER_PX,
    _FONT,
    _MIME_JOB_ID,
    queue_menu_stylesheet,
    job_accepts_drop as _job_accepts_drop,
    job_can_remove as _job_can_remove,
    status_dot_style as _status_dot_style,
)
from steempeg.ui.ui_density import COMFORT, UiDensity
from steempeg.ui import ui_theme as ut
from steempeg.ui.render_queue_drag import render_lifted_card_pixmap
from steempeg.ui.widgets.press_feedback import reset_card_press, set_card_pressed
from steempeg.ui.library.card_sizes import (
    CARD_SIZE_BIG,
    queue_card_size_spec,
)

# Match library grid card width; queue footer is taller (more metadata lines).
_CARD_W = 280
_THUMB_H = 148
_TEXT_H = 96
_CARD_H = _THUMB_H + _TEXT_H
_STATUS_DOT = 26
_REMOVE_BTN_STYLE = """
    QPushButton#queueRemoveBtn {
        background-color: rgba(120, 45, 45, 0.92);
        border: 1px solid #aa4444;
        color: #ffcccc;
        font-size: 13px;
        font-weight: bold;
        border-radius: 13px;
        padding: 0;
    }
    QPushButton#queueRemoveBtn:hover {
        background-color: #cc3333;
        color: #ffffff;
        border: 1px solid #ff6666;
    }
"""


class QueueGridJobCard(QWidget):
    clicked = Signal(str)
    go_to_clip_requested = Signal(str)
    remove_requested = Signal(str)
    dropped_on = Signal(str, str)
    drag_started = Signal(str)
    drag_finished = Signal(str)

    def __init__(
        self,
        job: RenderJob,
        selected: bool = False,
        cache_dir: str | None = None,
        parent=None,
        *,
        dense: UiDensity | None = None,
        card_size: str | None = None,
    ):
        super().__init__(parent)
        self._cache_dir = cache_dir or os.path.join(get_save_directory(), "cache")
        self._dense = dense or COMFORT
        self._size_spec = queue_card_size_spec(card_size, default=CARD_SIZE_BIG)
        card_w = self._size_spec.card_w
        thumb_h = self._size_spec.thumb_h
        text_h = self._size_spec.text_h
        card_h = self._size_spec.card_h
        self.setObjectName("QueueGridJobCard")
        self._job = job
        self._job_id = job.id
        self._drag_start = QPoint()
        self._selected = selected
        self._hovered = False
        self._drop_highlight = False
        self._press_on_remove = False
        self.setFixedSize(card_w, card_h)
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptDrops(_job_accepts_drop(job))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._thumb_label = QLabel()
        self._thumb_label.setFixedSize(card_w, thumb_h)
        self._thumb_label.setStyleSheet("background-color: #1a1a1a; border: none;")

        thumb_path = resolve_clip_thumbnail(
            job.clip_path, self._cache_dir, allow_generate=False
        )
        if thumb_path:
            pixmap = QPixmap(thumb_path)
            if not pixmap.isNull():
                self._thumb_label.setPixmap(
                    pixmap.scaled(
                        card_w,
                        thumb_h,
                        Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation,
                    )
                )

        thumb_wrap = QWidget()
        thumb_wrap.setFixedSize(card_w, thumb_h)
        thumb_lay = QVBoxLayout(thumb_wrap)
        thumb_lay.setContentsMargins(0, 0, 0, 0)
        thumb_lay.addWidget(self._thumb_label)

        color = render_status_color(job.status, "#ffcc00")
        self._index_badge = QLabel(str(job.queue_index), thumb_wrap)
        self._index_badge.setFixedSize(_STATUS_DOT, _STATUS_DOT)
        self._index_badge.setAlignment(Qt.AlignCenter)
        self._index_badge.setStyleSheet(_status_dot_style(color, dense=self._dense))
        self._index_badge.move(8, 8)

        icon_path = job.game_icon_path
        unknown = get_resource_path("unknown_icon.png")
        pix_path = icon_path if icon_path and os.path.exists(icon_path) else unknown
        from steempeg.ui.icon_utils import apply_square_icon

        self._icon_label = QLabel(thumb_wrap)
        self._icon_label.move(8, thumb_h - 32)
        shaped = None
        if pix_path and os.path.exists(pix_path):
            from steempeg.ui.icon_shape import shaped_game_icon_pixmap

            src = QPixmap(pix_path)
            if not src.isNull():
                shaped = shaped_game_icon_pixmap(src, 24)
        apply_square_icon(self._icon_label, shaped, 24)

        self._btn_remove = None
        if _job_can_remove(job):
            self._btn_remove = QPushButton("✕", self)
            self._btn_remove.setObjectName("queueRemoveBtn")
            self._btn_remove.setFixedSize(_STATUS_DOT, _STATUS_DOT)
            self._btn_remove.setCursor(Qt.PointingHandCursor)
            self._btn_remove.setToolTip("Remove from queue")
            self._btn_remove.setStyleSheet(_REMOVE_BTN_STYLE)
            self._btn_remove.clicked.connect(self._on_remove_clicked)
            self._btn_remove.move(card_w - 34, 8)

        text_widget = QWidget()
        text_widget.setFixedHeight(text_h)
        self._text_widget = text_widget
        self._apply_footer_style()
        text_layout = QVBoxLayout(text_widget)
        # Padding matched to the comfortable 3-line reference block (12px sides, ~8/10 vertical).
        pad = 8 if self._size_spec.footer_mode != "info" else 4
        text_layout.setContentsMargins(pad, 6, pad, 6)
        text_layout.setSpacing(2 if self._size_spec.footer_mode != "full" else 3)

        title_text = job.game_name.strip() or os.path.basename(job.clip_path)
        tip = "\n".join(
            p
            for p in (
                title_text,
                format_job_datetime_line(job),
                format_job_preset(job.settings),
                format_job_output(job),
            )
            if p
        )
        self.setToolTip(tip)
        self._index_badge.setToolTip(job.error_message)

        self._title_label = ElidedLabel()
        self._title_label.setText(title_text)
        self._title_label.setStyleSheet(
            "QLabel { color: #e0e0e0; font-weight: bold; font-size: 13px; "
            "background: transparent; border: none; }"
        )

        self._meta_label = QLabel(format_job_datetime_line(job))
        self._meta_label.setStyleSheet(
            f"QLabel {{ color: #888888; font-size: 11px; background: transparent; border: none; {_FONT} }}"
        )

        self._preset_label = QLabel(format_job_preset(job.settings))
        self._preset_label.setStyleSheet(
            f"color: #c4b5e8; font-size: 11px; background: transparent; {_FONT}"
        )

        trim_text = format_job_trim(job.settings)
        has_trim = job_has_trim(job.settings)
        self._trim_label = QLabel(trim_text)
        self._trim_label.setStyleSheet(
            f"color: #b29ae7; font-size: 11px; background: transparent; {_FONT}"
        )
        self._trim_label.setToolTip(format_job_trim_details(job.settings) if has_trim else "")
        self._trim_label.setVisible(has_trim)

        self._output_label = ElidedLabel()
        self._output_label.setStyleSheet(
            f"color: #999999; font-size: 11px; background: transparent; {_FONT}"
        )
        self._output_label.setText(format_job_output(job))

        if self._size_spec.footer_mode == "info":
            info = QLabel("ⓘ")
            info.setStyleSheet(
                "QLabel { color: #b29ae7; font-weight: bold; font-size: 12px; "
                "background: transparent; border: none; }"
            )
            info.setAlignment(Qt.AlignCenter)
            info.setToolTip(tip)
            text_layout.addWidget(info)
            self._title_label.hide()
            self._meta_label.hide()
            self._preset_label.hide()
            self._trim_label.hide()
            self._output_label.hide()
        elif self._size_spec.footer_mode == "compact":
            text_layout.addWidget(self._title_label)
            text_layout.addWidget(self._meta_label)
            self._preset_label.hide()
            self._trim_label.hide()
            self._output_label.hide()
        else:
            text_layout.addWidget(self._title_label)
            text_layout.addWidget(self._meta_label)
            text_layout.addWidget(self._preset_label)
            text_layout.addWidget(self._trim_label)
            text_layout.addWidget(self._output_label)

        layout.addWidget(thumb_wrap)
        layout.addWidget(text_widget)

        self._border_overlay = QFrame(self)
        self._border_overlay.setGeometry(0, 0, card_w, card_h)
        self._border_overlay.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        for child in self.findChildren(QWidget):
            if child in (self, self._border_overlay, self._btn_remove):
                continue
            child.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        self._border_overlay.raise_()
        self._index_badge.raise_()
        if self._btn_remove is not None:
            self._btn_remove.raise_()
        self._apply_border_style()

    def _on_remove_clicked(self) -> None:
        self.remove_requested.emit(self._job_id)

    def apply_job(self, job: RenderJob, *, selected: bool) -> None:
        self._job = job
        self._selected = selected
        self._drop_highlight = False
        self._index_badge.setText(str(job.queue_index))
        self._index_badge.setToolTip(job.error_message)
        color = render_status_color(job.status, "#ffcc00")
        self._index_badge.setStyleSheet(
            _status_dot_style(color, dense=getattr(self, "_dense", None))
        )
        self._title_label.setText(job.game_name.strip() or os.path.basename(job.clip_path))
        self._meta_label.setText(format_job_datetime_line(job))
        self._preset_label.setText(format_job_preset(job.settings))
        trim_text = format_job_trim(job.settings)
        has_trim = job_has_trim(job.settings)
        self._trim_label.setText(trim_text)
        self._trim_label.setToolTip(format_job_trim_details(job.settings) if has_trim else "")
        self._trim_label.setVisible(has_trim)
        self._output_label.setText(format_job_output(job))
        self.setAcceptDrops(_job_accepts_drop(job))
        self._apply_border_style()

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self._apply_border_style()

    def _apply_footer_style(self) -> None:
        w = getattr(self, "_text_widget", None)
        if w is None:
            return
        w.setStyleSheet(ut.queue_grid_footer_stylesheet(radius=9))

    def _apply_border_style(self) -> None:
        _, _, idle_border = ut.clip_card_chrome()
        ring = QUEUE_CARD_BORDER_PX
        if self._drop_highlight:
            border = f"{ring}px dashed #b29ae7"
        elif self._selected:
            border = f"{ring}px solid #b29ae7"
        elif self._hovered:
            border = f"{ring}px solid #7a6aa8"
        else:
            idle = idle_border if ut.get_ui_theme() != ut.UI_THEME_DEFAULT else "#444444"
            border = f"{ring}px solid {idle}"
        # Square top (thumb flush), rounded bottom — same as ClipCard.
        self._border_overlay.setStyleSheet(f"""
            QFrame {{
                background: transparent;
                border: {border};
                border-top-left-radius: 0px;
                border-top-right-radius: 0px;
                border-bottom-left-radius: 12px;
                border-bottom-right-radius: 12px;
            }}
        """)

    def enterEvent(self, event):
        self._hovered = True
        self._apply_border_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_border_style()
        super().leaveEvent(event)

    def _hit_remove_button(self, event) -> bool:
        if self._btn_remove is None or not self._btn_remove.isVisible():
            return False
        gp = event.globalPosition().toPoint()
        return self._btn_remove.rect().contains(self._btn_remove.mapFromGlobal(gp))

    def mousePressEvent(self, event):
        if self._hit_remove_button(event):
            self._press_on_remove = True
            return
        self._press_on_remove = False
        if event.button() == Qt.LeftButton:
            self._drag_start = event.position().toPoint()
            set_card_pressed(self, True)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if self._press_on_remove:
            self._press_on_remove = False
            if self._hit_remove_button(event):
                self.remove_requested.emit(self._job_id)
            return
        if event.button() == Qt.LeftButton:
            set_card_pressed(self, False)
            if (event.position().toPoint() - self._drag_start).manhattanLength() < 8:
                self.clicked.emit(self._job_id)
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_on_remove:
            return
        if not (event.buttons() & Qt.LeftButton):
            return
        if self._job.status != JobStatus.QUEUED:
            return
        if (event.position().toPoint() - self._drag_start).manhattanLength() < QApplication.startDragDistance():
            return
        drag = QDrag(self)
        mime = QMimeData()
        mime.setData(_MIME_JOB_ID, self._job_id.encode("utf-8"))
        drag.setMimeData(mime)
        reset_card_press(self)
        drag.setPixmap(render_lifted_card_pixmap(self))
        drag.setHotSpot(event.position().toPoint())
        self.drag_started.emit(self._job_id)
        try:
            drag.exec(Qt.DropAction.MoveAction)
        finally:
            self.drag_finished.emit(self._job_id)

    def dragEnterEvent(self, event):
        if not _job_accepts_drop(self._job):
            return
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            raw = event.mimeData().data(_MIME_JOB_ID)
            source_id = bytes(raw).decode("utf-8") if raw else ""
            if source_id and source_id != self._job_id:
                self._drop_highlight = True
                self._apply_border_style()
                event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self._drop_highlight = False
        self._apply_border_style()
        super().dragLeaveEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self._drop_highlight = False
        self._apply_border_style()
        raw = event.mimeData().data(_MIME_JOB_ID)
        if not raw:
            return
        source_id = bytes(raw).decode("utf-8")
        if source_id and source_id != self._job_id:
            self.dropped_on.emit(source_id, self._job_id)
        event.acceptProposedAction()

    def contextMenuEvent(self, event):
        menu = QMenu(self)
        menu.setStyleSheet(queue_menu_stylesheet())
        job = self._job
        is_done = job.status == JobStatus.COMPLETED
        output_dir = os.path.dirname(job.output_file) if job.output_file else ""

        act_select = menu.addAction("▶️  Select in editor")
        act_select.triggered.connect(lambda: self.clicked.emit(self._job_id))

        is_file_src = bool(job.clip_path) and os.path.isfile(job.clip_path)
        act_goto = menu.addAction("🔍  Go to File" if is_file_src else "🔍  Go to Clip")
        act_goto.setEnabled(bool(job.clip_path))
        act_goto.triggered.connect(lambda: self.go_to_clip_requested.emit(self._job_id))

        from steempeg.ui.queue_preset_menu import add_export_preset_menu_actions

        add_export_preset_menu_actions(menu, self, self._job_id)

        act_open_clip = menu.addAction("📂  Open clip folder")
        act_open_clip.setEnabled(
            bool(job.clip_path) and (os.path.isdir(job.clip_path) or os.path.isfile(job.clip_path))
        )
        act_open_clip.triggered.connect(lambda: paths.reveal_in_file_manager(job.clip_path))

        if is_done:
            act_open_out = menu.addAction("🎬  Open output folder")
            out_exists = bool(job.output_file and os.path.isfile(job.output_file)) or (
                bool(output_dir) and os.path.isdir(output_dir)
            )
            act_open_out.setEnabled(out_exists)
            act_open_out.triggered.connect(
                lambda: paths.reveal_in_file_manager(job.output_file or output_dir)
            )

        if _job_can_remove(job):
            menu.addSeparator()
            act_remove = menu.addAction("🗑️  Remove from queue")
            act_remove.triggered.connect(lambda: self.remove_requested.emit(self._job_id))

        menu.exec(event.globalPos())

    def apply_ui_theme_chrome(self) -> None:
        """Re-tint footer + idle border after Settings → Visual theme change."""
        _, plate, _ = ut.clip_card_chrome()
        self._thumb_label.setStyleSheet(f"background-color: {plate}; border: none;")
        self._apply_footer_style()
        self._apply_border_style()
