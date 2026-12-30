"""Right-side render queue panel — list or grid job cards with status colours."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
import time

from PySide6.QtCore import Qt, Signal, QMimeData, QPoint, QEvent, QSize, QTimer
from PySide6.QtGui import QDrag, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from steempeg.infra import paths
from steempeg.infra.paths import get_save_directory
from steempeg.ui.icon_assets import load_icon
from steempeg.ui.pro_appearance import render_status_color, set_accent_stylesheet
from steempeg.render.queue import JobStatus, RenderJob
from steempeg.render.queue_display import (
    format_job_datetime_line,
    format_job_output,
    format_job_preset,
    format_job_trim,
    format_job_trim_details,
    job_has_trim,
)
from steempeg.ui.layout_defaults import (
    LIBRARY_TAB_TO_TOOLBAR_SPACING,
    RENDER_QUEUE_BOTTOM_INSET,
)
from steempeg.ui.library.library_styles import LIBRARY_SCROLLBAR_VERTICAL
from steempeg.ui.library.library_tab import LibraryTabWidget
from steempeg.ui.widgets.elided_label import ElidedLabel
from steempeg.ui.widgets.steempeg_check import SteempegCheckBox
from steempeg.ui.queue_card_shared import (
    QUEUE_CARD_BORDER_PX,
    STATUS_BORDER_IDLE,
    _FONT,
    _LIST_THUMB_H,
    _LIST_THUMB_W,
    _MIME_JOB_ID,
    _QUEUE_CHROME_INSET,
    queue_menu_stylesheet,
    build_queue_thumb_strip,
    job_accepts_drop as _job_accepts_drop,
    job_can_remove as _job_can_remove,
    set_game_icon_label,
    start_card_peek_pulse,
    status_border_for_job,
    status_card_background,
    status_dot_style as _status_dot_style,
    stop_card_peek_pulse,
)
from steempeg.ui.ui_density import (
    COMFORT,
    UiDensity,
    tab_label,
    toolbar_mega_pill_style,
)
from steempeg.ui import ui_theme as ut
from steempeg.ui.widgets.thumb_loading_overlay import ThumbLoadingOverlay
from steempeg.ui.widgets.view_mode_toggle import ViewModeChrome

_LIST_TITLE_ICON = 28
_DELETOR_TAB_LABEL = "🧹 Smart Deletor"

_DISPOSE_SINK: QWidget | None = None


def _dispose_queue_card(w: QWidget) -> None:
    """Hide + sink-parent before delete — setParent(None) flashes top-level windows on xcb."""
    global _DISPOSE_SINK
    try:
        w.hide()
        w.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        if _DISPOSE_SINK is None:
            sink = QWidget()
            sink.setObjectName("queuePanelDisposeSink")
            sink.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
            sink.hide()
            _DISPOSE_SINK = sink
        w.setParent(_DISPOSE_SINK)
    except RuntimeError:
        return
    w.deleteLater()


from steempeg.ui.render_queue_grid import (
    QueueGridJobCard,
    _CARD_H as _GRID_CARD_H,
    _CARD_W as _GRID_CARD_W,
    _REMOVE_BTN_STYLE,
)
from steempeg.ui.render_queue_drag import (
    QueueDragAnimator,
    build_reorder_request,
    render_lifted_card_pixmap,
)
from steempeg.ui.widgets.press_feedback import reset_card_press, set_card_pressed
_SPLITTER_GUTTER = 10


# Full preview cards per Add-to-queue hover; the rest collapse into one "+N more".
_PEEK_FULL_MAX = 12
# Re-hovering Add to queue within this window reuses the built preview jobs.
_PEEK_JOB_CACHE_S = 20.0

_PEEK_BADGE_STYLE = (
    "QLabel#queueAddPeekBadge {"
    " background-color: rgba(81, 56, 230, 0.92); color: #ffffff;"
    " border: 1px solid #b29ae7; border-radius: 11px;"
    f" font-size: 11px; font-weight: bold; padding: 0 9px; {_FONT} }}"
)


class _QueueAddPeekGhost(QFrame):
    """Dashed placeholder: where a clip would land if you choose Add to queue.

    With a preview *job* it wraps the real queue card (thumb, icon, title, date,
    preset, output) under a dashed ring; without one it falls back to a plain
    title-only placeholder.
    """

    def __init__(
        self,
        clip_path: str,
        *,
        grid: bool,
        cache_dir: str | None,
        title: str,
        thumb_w: int = _LIST_THUMB_W,
        thumb_h: int = _LIST_THUMB_H,
        card_w: int | None = None,
        card_h: int | None = None,
        job: RenderJob | None = None,
        jobs: list[RenderJob] | None = None,
        dense: UiDensity | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self.setObjectName("queueAddPeekGhost")
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._ring: QFrame | None = None
        self._badge: QLabel | None = None
        self._grid = bool(grid)
        hint = "Would be added"
        if job is not None:
            self._build_from_job(
                job,
                grid=grid,
                cache_dir=cache_dir,
                jobs=jobs,
                thumb_w=thumb_w,
                thumb_h=thumb_h,
                dense=dense,
            )
            start_card_peek_pulse(self)
            return
        set_accent_stylesheet(
            self,
            f"""
            QFrame#queueAddPeekGhost {{
                background-color: rgba(178, 154, 231, 0.14);
                border: {QUEUE_CARD_BORDER_PX}px dashed #b29ae7;
                border-radius: 12px;
            }}
            QFrame#queueAddPeekGhost QLabel {{
                background: transparent; border: none; {_FONT}
            }}
            """
        )
        if grid:
            self.setFixedSize(card_w or _GRID_CARD_W, card_h or _GRID_CARD_H)
            lay = QVBoxLayout(self)
            lay.setContentsMargins(10, 10, 10, 10)
            lay.setSpacing(4)
            plus = QLabel("+")
            plus.setAlignment(Qt.AlignmentFlag.AlignCenter)
            plus.setStyleSheet(_status_dot_style("#ffcc00"))
            plus.setFixedSize(26, 26)
            name = ElidedLabel(title)
            name.setStyleSheet(f"color: #f0f0f0; font-weight: bold; font-size: 12px; {_FONT}")
            sub = QLabel(hint)
            set_accent_stylesheet(sub, f"color: #b29ae7; font-size: 11px; {_FONT}")
            lay.addWidget(plus, 0, Qt.AlignmentFlag.AlignLeft)
            lay.addWidget(name)
            lay.addWidget(sub)
            lay.addStretch(1)
        else:
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.setFixedHeight(int(thumb_h) + 12)
            lay = QHBoxLayout(self)
            lay.setContentsMargins(6, 6, 6, 6)
            lay.setSpacing(8)
            thumb = QLabel()
            thumb.setFixedSize(int(thumb_w), int(thumb_h))
            thumb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            set_accent_stylesheet(
                thumb,
                "background-color: #1a1a1a; border: none; border-radius: 8px;"
                f" color: #b29ae7; font-size: 22px; font-weight: bold; {_FONT}"
            )
            pix = None
            try:
                from steempeg.core.clip_thumbnails import resolve_clip_thumbnail

                thumb_path = resolve_clip_thumbnail(
                    clip_path, cache_dir, allow_generate=False
                )
                if thumb_path:
                    pix = QPixmap(thumb_path)
            except Exception:
                pix = None
            if pix is not None and not pix.isNull():
                thumb.setPixmap(
                    pix.scaled(
                        int(thumb_w),
                        int(thumb_h),
                        Qt.AspectRatioMode.KeepAspectRatioByExpanding,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                )
            else:
                thumb.setText("+")
            col = QVBoxLayout()
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(2)
            name = ElidedLabel(title)
            name.setStyleSheet(
                f"color: #f0f0f0; font-weight: bold; font-size: 13px; {_FONT}"
            )
            name.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            sub = QLabel(hint)
            set_accent_stylesheet(sub, f"color: #b29ae7; font-size: 11px; {_FONT}")
            sub.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            col.addWidget(name)
            col.addWidget(sub)
            col.addStretch(1)
            lay.addWidget(thumb, 0, Qt.AlignmentFlag.AlignVCenter)
            lay.addLayout(col, 1)
        start_card_peek_pulse(self)

    def _build_from_job(
        self,
        job: RenderJob,
        *,
        grid: bool,
        cache_dir: str | None,
        jobs: list[RenderJob] | None,
        thumb_w: int,
        thumb_h: int,
        dense: UiDensity | None,
    ) -> None:
        self.setStyleSheet("QFrame#queueAddPeekGhost { background: transparent; border: none; }")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        if grid:
            card = QueueGridJobCard(job, cache_dir=cache_dir, dense=dense, parent=self)
            self.setFixedSize(card.size())
            radii = "border-radius: 0px; border-bottom-left-radius: 12px; border-bottom-right-radius: 12px;"
        else:
            card = QueueJobCard(
                job,
                cache_dir=cache_dir,
                jobs=list(jobs or []) + [job],
                thumb_w=thumb_w,
                thumb_h=thumb_h,
                dense=dense,
                parent=self,
            )
            self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            self.setFixedHeight(card.sizeHint().height())
            radii = "border-radius: 12px;"
            # Neutral face: the ghost is not "Ready" yet, and the dashed ring is the outline.
            card._apply_card_style = lambda: None
            card.setStyleSheet(
                f"QueueJobCard {{ background-color: {ut.queue_job_card_face(selected=False, ready_tint=False)};"
                f" border: {QUEUE_CARD_BORDER_PX}px solid transparent; border-radius: 12px; }}"
                f" QLabel {{ background: transparent; border: none; {_FONT} }}"
            )
        remove_btn = getattr(card, "_btn_remove", None)
        if remove_btn is not None:
            # Compact relayout re-shows it, so drop it instead of hiding.
            card._btn_remove = None
            remove_btn.hide()
            remove_btn.deleteLater()
        card.setAcceptDrops(False)
        card.setToolTip("")
        for w in [card, *card.findChildren(QWidget)]:
            w.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        lay.addWidget(card)

        self._ring = QFrame(self)
        self._ring.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        set_accent_stylesheet(
            self._ring,
            f"QFrame {{ background-color: rgba(178, 154, 231, 0.10);"
            f" border: {QUEUE_CARD_BORDER_PX}px dashed #b29ae7; {radii} }}"
        )
        self._badge = QLabel("+ Would be added", self)
        self._badge.setObjectName("queueAddPeekBadge")
        self._badge.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        set_accent_stylesheet(self._badge, _PEEK_BADGE_STYLE)
        self._badge.setFixedHeight(22)
        self._badge.adjustSize()
        self._place_overlays()

    def _place_overlays(self) -> None:
        if self._ring is not None:
            self._ring.setGeometry(0, 0, self.width(), self.height())
            self._ring.raise_()
        if self._badge is not None:
            if self._grid:
                self._badge.move(max(4, self.width() - self._badge.width() - 8), 8)
            else:
                # List: sit on the thumb so the title / preset rows stay readable.
                self._badge.move(12, max(4, self.height() - self._badge.height() - 12))
            self._badge.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._place_overlays()
_GRID_GAP = 10
_QUEUE_TOGGLE_ACTIVE = (
    "background-color: #5138e6; color: #ffffff; border-radius: 12px;"
    " font-weight: bold; font-size: 12px; padding: 6px 16px; border: none;"
)
_QUEUE_TOGGLE_INACTIVE = (
    "background-color: transparent; color: #888888; border-radius: 12px;"
    " font-weight: bold; font-size: 12px; padding: 6px 16px; border: none;"
)
# Lavender pill matches Clips Manager — painted capsule via SteempegVerticalScrollBar.
_SCROLL_STYLE = """
    QScrollArea { background: transparent; border: none; }
    QWidget#queueListHost { background: transparent; }
    QWidget#queueEmptyCenter { background: transparent; }
""" + LIBRARY_SCROLLBAR_VERTICAL
_EMPTY_PANEL_STYLE = (
    "QFrame#queueEmptyPanel {"
    " background-color: #262229; border: 1px solid #3d3d45; border-radius: 18px; }"
)


class QueueJobCard(QFrame):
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
        jobs: list[RenderJob] | None = None,
        thumb_w: int = _LIST_THUMB_W,
        thumb_h: int = _LIST_THUMB_H,
        dense: UiDensity | None = None,
    ):
        super().__init__(parent)
        self._cache_dir = cache_dir
        self._dense = dense or COMFORT
        self.setObjectName("QueueJobCard")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self._job = job
        self._job_id = job.id
        self._jobs_snapshot = list(jobs) if jobs is not None else [job]
        self._drag_start = QPoint()
        self._selected = selected
        self._drop_highlight = False
        self._hovered = False
        self._press_on_remove = False
        self.setCursor(Qt.PointingHandCursor)
        self.setAcceptDrops(_job_accepts_drop(job))
        self.setMinimumWidth(0)
        self._apply_card_style()

        root = QHBoxLayout(self)
        root.setContentsMargins(6, 6, 6, 6)
        root.setSpacing(8)

        thumb_wrap, self._num_label, _ = build_queue_thumb_strip(
            job,
            width=thumb_w,
            height=thumb_h,
            show_game_icon=False,
            cache_dir=self._cache_dir,
            dense=self._dense,
        )
        thumb_wrap.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        root.addWidget(thumb_wrap, 0, Qt.AlignmentFlag.AlignTop)
        self._thumb_wrap = thumb_wrap
        self._loading = False
        self._load_overlay = ThumbLoadingOverlay(thumb_wrap, radius=12.0, pen_w=3)
        self._load_overlay.setGeometry(0, 0, thumb_w, thumb_h)
        self._load_overlay.hide()

        text_col = QVBoxLayout()
        text_col.setSpacing(3)
        text_col.setContentsMargins(0, 0, 0, 0)

        title_row_host = QWidget()
        title_row_host.setFixedHeight(_LIST_TITLE_ICON)
        title_row_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        title_row = QHBoxLayout(title_row_host)
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(8)

        self._game_icon = QLabel()
        set_game_icon_label(self._game_icon, job, size=_LIST_TITLE_ICON)
        title_row.addWidget(self._game_icon, 0, Qt.AlignmentFlag.AlignTop)

        title_text = job.game_name.strip() or os.path.basename(job.clip_path)
        title_wrap = QWidget()
        title_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        title_wrap.setMinimumWidth(0)
        title_wrap_lay = QHBoxLayout(title_wrap)
        title_wrap_lay.setContentsMargins(0, 0, 0, 0)
        title = ElidedLabel(title_text)
        title.setStyleSheet(f"color: #f0f0f0; font-weight: bold; font-size: 13px; {_FONT}")
        title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        title.setMinimumWidth(0)
        self._title_label = title
        title_wrap_lay.addWidget(title, 1)
        title_row.addWidget(title_wrap, 1, Qt.AlignmentFlag.AlignVCenter)
        text_col.addWidget(title_row_host)

        meta = ElidedLabel(format_job_datetime_line(job))
        meta.setStyleSheet(f"color: #888888; font-size: 11px; {_FONT}")
        meta.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        meta.setMinimumWidth(0)
        self._meta_label = meta

        preset = ElidedLabel(format_job_preset(job.settings))
        preset.setStyleSheet(f"color: #c4b5e8; font-size: 11px; {_FONT}")
        preset.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        preset.setMinimumWidth(0)
        self._preset_label = preset

        trim_text = format_job_trim(job.settings)
        has_trim = job_has_trim(job.settings)
        trim_lbl = ElidedLabel(trim_text, self)
        trim_lbl.setStyleSheet(f"color: #b29ae7; font-size: 11px; {_FONT}")
        trim_lbl.setVisible(has_trim)
        trim_lbl.setToolTip(format_job_trim_details(job.settings) if has_trim else "")
        trim_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        trim_lbl.setMinimumWidth(0)
        self._trim_label = trim_lbl

        out_text = format_job_output(job)
        out_line = ElidedLabel(out_text)
        out_line.setStyleSheet(f"color: #999999; font-size: 11px; {_FONT}")
        out_line.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        out_line.setMinimumWidth(0)
        self._out_label = out_line

        text_col.addWidget(meta)
        text_col.addWidget(preset)
        text_col.addWidget(trim_lbl)
        text_col.addWidget(out_line)

        text_host = QWidget()
        text_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        text_host.setMinimumWidth(0)
        text_host.setLayout(text_col)
        root.addWidget(text_host, 1, Qt.AlignmentFlag.AlignTop)

        self._btn_remove = None
        if _job_can_remove(job):
            self._btn_remove = QPushButton("✕")
            self._btn_remove.setObjectName("queueRemoveBtn")
            self._btn_remove.setFixedSize(26, 26)
            self._btn_remove.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self._btn_remove.setToolTip("Remove from queue")
            self._btn_remove.setCursor(Qt.PointingHandCursor)
            self._btn_remove.setStyleSheet(_REMOVE_BTN_STYLE)
            self._btn_remove.clicked.connect(lambda: self.remove_requested.emit(self._job_id))
            root.addWidget(self._btn_remove, 0, Qt.AlignTop)

        for label in self.findChildren(QLabel):
            if label is self._btn_remove:
                continue
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        # Fixed vertical: keep natural row height; scroll instead of squash.
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMinimumWidth(0)
        self.setMinimumHeight(thumb_h + 12)
        self._thumb_wrap = thumb_wrap
        self._text_host = text_host
        self._title_row_host = title_row_host
        self._thumb_w = thumb_w
        self._thumb_h = thumb_h
        self._compact_level = -1
        self._refresh_num_style()
        # Defer once so the first layout pass can apply compact mode.
        QTimer.singleShot(0, self._adapt_to_width)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._adapt_to_width()

    def _adapt_to_width(self) -> None:
        """Collapse card chrome when the queue column is too narrow for full list rows.

        Full list rows need thumb + text + remove. Below that, hide the thumb and
        secondary lines so labels don't overflow into floating text fragments
        (and stress DWM next to the mpv surface).
        """
        w = int(self.width() or 0)
        if w <= 1:
            return
        # 0 = full, 1 = no thumb, 2 = title+path only
        need = self._thumb_w + 26 + 80  # thumb + remove + min text
        if w < need - 40:
            level = 2 if w < max(160, self._thumb_w) else 1
        else:
            level = 0
        if level == self._compact_level:
            return
        self._compact_level = level

        show_thumb = level == 0
        show_meta = level < 2
        if hasattr(self, "_thumb_wrap") and self._thumb_wrap is not None:
            self._thumb_wrap.setVisible(show_thumb)
        if hasattr(self, "_game_icon"):
            self._game_icon.setVisible(level < 2)
        if self._btn_remove is not None:
            self._btn_remove.setVisible(level < 2)
        if hasattr(self, "_meta_label"):
            self._meta_label.setVisible(show_meta)
        if hasattr(self, "_preset_label"):
            self._preset_label.setVisible(show_meta)
        if hasattr(self, "_trim_label"):
            has_trim = job_has_trim(self._job.settings)
            self._trim_label.setVisible(show_meta and has_trim)
        # Keep title + output path always — they elide.
        if show_thumb:
            self.setMinimumHeight(self._thumb_h + 12)
        else:
            self.setMinimumHeight(48 if level == 1 else 40)

    def apply_job(
        self,
        job: RenderJob,
        *,
        selected: bool,
        jobs: list[RenderJob] | None = None,
    ) -> None:
        """Update card visuals without rebuilding the widget."""
        self._job = job
        self._selected = selected
        if jobs is not None:
            self._jobs_snapshot = list(jobs)
        self._drop_highlight = False
        self._num_label.setText(str(job.queue_index))
        if hasattr(self, "_game_icon"):
            set_game_icon_label(self._game_icon, job, size=_LIST_TITLE_ICON)
        if hasattr(self, "_title_label"):
            title_text = job.game_name.strip() or os.path.basename(job.clip_path)
            self._title_label.setText(title_text)
        if hasattr(self, "_meta_label"):
            self._meta_label.setText(format_job_datetime_line(job))
        if hasattr(self, "_preset_label"):
            self._preset_label.setText(format_job_preset(job.settings))
        if hasattr(self, "_trim_label"):
            trim_text = format_job_trim(job.settings)
            has_trim = job_has_trim(job.settings)
            self._trim_label.setText(trim_text)
            self._trim_label.setToolTip(format_job_trim_details(job.settings) if has_trim else "")
        if hasattr(self, "_out_label"):
            self._out_label.setText(format_job_output(job))
        self.setAcceptDrops(_job_accepts_drop(job))
        self._refresh_num_style()
        self._apply_card_style()
        self._compact_level = -1
        self._adapt_to_width()

    def set_selected(self, selected: bool) -> None:
        if self._selected == selected:
            return
        self._selected = selected
        self._apply_card_style()

    def set_loading(self, loading: bool, *, percent: int | None = None) -> None:
        self._loading = bool(loading)
        overlay = getattr(self, "_load_overlay", None)
        wrap = getattr(self, "_thumb_wrap", None)
        if overlay is None or wrap is None:
            return
        if self._loading:
            overlay.setGeometry(0, 0, wrap.width() or self._thumb_w, wrap.height() or self._thumb_h)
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

    def _refresh_num_style(self) -> None:
        self._num_label.setToolTip(self._job.error_message)
        color = render_status_color(self._job.status, "#ffcc00")
        self._num_label.setStyleSheet(
            _status_dot_style(color, dense=getattr(self, "_dense", None))
        )

    def _apply_card_style(self) -> None:
        # Portable: status outline only (no wash for waiting queued). Desktop keeps
        # the Ready yellow fill; running/error/done use the same border colours.
        status_border, _status_w = status_border_for_job(self._job, self._jobs_snapshot)
        bg = status_card_background(
            self._job, self._jobs_snapshot, selected=self._selected
        )
        ring = QUEUE_CARD_BORDER_PX
        if self._drop_highlight:
            border = f"{ring}px dashed #b29ae7"
        elif self._selected:
            border = f"{ring}px solid #b29ae7"
        elif self._hovered:
            # Idle gray → purple hover; keep pipeline colour visible otherwise.
            hover = "#7a6aa8" if status_border == STATUS_BORDER_IDLE else status_border
            border = f"{ring}px solid {hover}"
        else:
            border = f"{ring}px solid {status_border}"
        self.setStyleSheet(f"""
            QueueJobCard {{
                background-color: {bg};
                border: {border};
                border-radius: 12px;
            }}
            QLabel {{ background: transparent; border: none; {_FONT} }}
            QPushButton#queueRemoveBtn {{
                background-color: rgba(120, 45, 45, 0.55);
                border: 1px solid #aa4444;
                color: #ffcccc;
                font-size: 13px;
                font-weight: bold;
                border-radius: 12px;
                padding: 0;
            }}
            QPushButton#queueRemoveBtn:hover {{
                background-color: #cc3333;
                color: #ffffff;
                border: 1px solid #ff6666;
            }}
        """)

    def set_drop_highlight(self, active: bool) -> None:
        if self._drop_highlight == active:
            return
        self._drop_highlight = active
        self._apply_card_style()

    def enterEvent(self, event):
        self._hovered = True
        self._apply_card_style()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_card_style()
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
        if getattr(self, "_press_on_remove", False):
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
        if getattr(self, "_press_on_remove", False):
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
        try:
            self.update()
        except RuntimeError:
            pass

    def dragEnterEvent(self, event):
        if not _job_accepts_drop(self._job):
            return
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            raw = event.mimeData().data(_MIME_JOB_ID)
            source_id = bytes(raw).decode("utf-8") if raw else ""
            if source_id and source_id != self._job_id:
                self.set_drop_highlight(True)
                event.acceptProposedAction()

    def dragLeaveEvent(self, event):
        self.set_drop_highlight(False)
        super().dragLeaveEvent(event)

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            event.acceptProposedAction()

    def dropEvent(self, event):
        self.set_drop_highlight(False)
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
        clip_exists = bool(job.clip_path) and (
            os.path.isdir(job.clip_path) or os.path.isfile(job.clip_path)
        )
        act_open_clip.setEnabled(clip_exists)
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


class _QueueScrollContent(QWidget):
    """Scroll-area body: min height tracks preferred height so cards are not squashed.

    QScrollArea(widgetResizable=True) sizes its widget from ``minimumSizeHint``.
    A VBox of Preferred/Minimum children reports a compressed minHint, so Qt
    shrinks rows toward ``minimumHeight`` before the scrollbar grows. Matching
    minHint **height** to sizeHint keeps natural card height and scrolls instead.

    Width stays unconstrained (0): elevating width from sizeHint (~card chrome /
    Fixed 280 grid) inflated the horizontal content floor and fought the right
    splitter open→kiss drag (Stage B).
    """

    def minimumSizeHint(self) -> QSize:  # noqa: N802 — Qt override
        hint = self.sizeHint()
        return QSize(0, max(0, int(hint.height())))


class QueueListHost(_QueueScrollContent):
    """Drop target for inserting at the end of the queue list."""

    dropped_at_end = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("queueListHost")
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event):
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            event.acceptProposedAction()

    def dragMoveEvent(self, event):
        if event.mimeData().hasFormat(_MIME_JOB_ID):
            event.acceptProposedAction()

    def dropEvent(self, event):
        raw = event.mimeData().data(_MIME_JOB_ID)
        if not raw:
            return
        source_id = bytes(raw).decode("utf-8")
        if source_id:
            self.dropped_at_end.emit(source_id)
        event.acceptProposedAction()


class RenderQueuePanel(QWidget):
    """Render queue column — header pill + list or grid of job cards."""

    job_selected = Signal(str)
    job_go_to_clip_requested = Signal(str)
    job_remove_requested = Signal(str)
    job_reorder_requested = Signal(str, str)
    job_reorder_after_requested = Signal(str, str)
    clear_queue_requested = Signal()
    history_requested = Signal()
    view_mode_changed = Signal(str)
    empty_hint_dismissed_changed = Signal(bool)
    smart_deletor_open_changed = Signal(bool)
    smart_deletor_created = Signal(object)  # SmartDeletorPanel
    page_changed = Signal(str)
    pin_toggled = Signal(bool)

    def __init__(self, initial_view_mode: str = "grid", parent=None):
        super().__init__(parent)
        self.setObjectName("render_queue_panel")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("background: transparent;")
        self._view_mode = initial_view_mode if initial_view_mode in ("list", "grid") else "grid"
        self._selected_id: str | None = None
        self._card_widgets: list = []
        self._jobs: list[RenderJob] = []
        self._empty_hint_dismissed = False
        self._density = COMFORT
        self._hover_hosted = False
        self._add_peek_key: tuple[str, ...] | None = None
        self._peek_ghosts: list[QWidget] = []
        self._peek_ghost_by_norm: dict[str, QWidget] = {}
        self._peek_index_by_norm: dict[str, int] = {}
        self._peek_job_cache: dict[str, tuple[float, RenderJob]] = {}
        self._peek_worker = None
        self._peek_stale_workers: list = []
        self._peek_showed_host = False
        self._rest_vscroll = 0
        self._peek_saved_v: int | None = None
        self._hold_rest_scroll = False
        self._applying_scroll = False

        outer = QVBoxLayout(self)
        self._outer_layout = outer
        self._gutter_on_left = True
        self._apply_splitter_gutter()
        outer.setSpacing(LIBRARY_TAB_TO_TOOLBAR_SPACING)

        tab_row = QHBoxLayout()
        tab_row.setContentsMargins(0, 2, 0, 4)
        tab_row.setSpacing(8)

        self._tab = LibraryTabWidget("🎬 Render Queue", "queue", closable=False)
        self._tab.set_active(True)
        self._tab.activated.connect(lambda _m: self.show_page("queue"))
        self._deletor_tab = LibraryTabWidget(_DELETOR_TAB_LABEL, "smart_deletor", closable=True)
        self._deletor_tab.activated.connect(lambda _m: self.show_page("smart_deletor"))
        self._deletor_tab.close_requested.connect(lambda _m: self.set_smart_deletor_open(False))
        self._deletor_tab.hide()
        self._btn_add_tab = QPushButton("+")
        self._btn_add_tab.setFixedSize(COMFORT.add_tab_size, COMFORT.add_tab_size)
        self._btn_add_tab.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_add_tab.setToolTip("Add or remove panels")
        self._btn_add_tab.setStyleSheet(ut.add_library_panel_button_stylesheet(COMFORT))
        self._btn_add_tab.clicked.connect(self._show_add_tab_menu)
        self._btn_pin = QPushButton("📌")
        self._btn_pin.setCheckable(True)
        self._btn_pin.setFixedSize(COMFORT.add_tab_size, COMFORT.add_tab_size)
        self._btn_pin.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_pin.setToolTip("Pin panel open")
        self._btn_pin.setStyleSheet(ut.queue_pin_button_stylesheet(COMFORT))
        self._btn_pin.toggled.connect(self._on_pin_toggled)
        self._btn_pin.hide()
        self._smart_deletor: QWidget | None = None
        self._page = "queue"
        self._peek_prev_page: str | None = None
        self._lbl_view = None  # set below
        tab_row.addStretch()
        tab_row.addWidget(self._tab)
        tab_row.addWidget(self._deletor_tab)
        tab_row.addWidget(self._btn_add_tab)
        tab_row.addWidget(self._btn_pin)
        tab_row.addStretch()
        outer.addLayout(tab_row)

        self._pages = QStackedWidget()
        self._pages.setStyleSheet("background: transparent;")
        self._queue_page = QWidget()
        self._queue_page.setStyleSheet("background: transparent;")
        queue_page_layout = QVBoxLayout(self._queue_page)
        queue_page_layout.setContentsMargins(0, 0, 0, 0)
        queue_page_layout.setSpacing(LIBRARY_TAB_TO_TOOLBAR_SPACING)
        self._pages.addWidget(self._queue_page)

        toolbar_row = QHBoxLayout()
        toolbar_row.setContentsMargins(_QUEUE_CHROME_INSET, 0, _QUEUE_CHROME_INSET, 0)
        toolbar_row.setSpacing(0)

        toolbar = QFrame()
        toolbar.setObjectName("queueToolbar")
        toolbar.setStyleSheet(
            toolbar_mega_pill_style(COMFORT, object_name="queueToolbar")
        )
        self._toolbar = toolbar
        self._tool_layout = QHBoxLayout(toolbar)
        self._tool_layout.setContentsMargins(16, 6, 16, 6)
        self._tool_layout.setSpacing(8)
        self._tool_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        tool_layout = self._tool_layout

        from steempeg.ui.widgets.chrome_buttons import (
            AlignedIconTextButton,
            CenteredToolbarIconButton,
        )

        # Clear — styled like the Clips Manager sort combo (rounded #383838 field).
        self._btn_clear = AlignedIconTextButton("Clear")
        self._btn_clear.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_clear.setToolTip("Clear the render queue")
        self._btn_clear.setIcon(load_icon("clear.png", 14))
        self._btn_clear.setIconSize(QSize(14, 14))
        self._btn_clear.setFixedHeight(32)
        self._btn_clear.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        self._btn_clear.setStyleSheet(f"""
            QPushButton {{
                background-color: #383838; color: #e0e0e0; border: 2px solid #4a4a4a;
                border-radius: 6px; padding: 4px 12px; font-size: 13px; font-weight: bold;
                font-family: {tok.FONT_APP};
            }}
            QPushButton:hover {{ background-color: #404040; color: #ffffff; border: 2px solid #6b5a8e; }}
            QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #b29ae7; }}
            QPushButton:disabled {{ background-color: #262626; color: #5a5a5a; border: 2px solid #333333; }}
        """)
        from PySide6.QtGui import QFont as _QF

        _clear_font = tok.ui_qfont(pixel_size=13, weight=_QF.Weight.Bold)
        self._btn_clear.setFont(_clear_font)
        self._btn_clear.clicked.connect(self.clear_queue_requested.emit)

        # History — styled like the Clips Manager Filter pill (square icon button).
        self._btn_history = CenteredToolbarIconButton()
        self._btn_history.setIcon(load_icon("history.png", 16))
        self._btn_history.setIconSize(QSize(16, 16))
        self._btn_history.setFixedSize(32, 32)
        self._btn_history.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_history.setToolTip("Render History — past batches and exports")
        self._btn_history.setStyleSheet("""
            QPushButton {
                background-color: #383838; border: 2px solid #444444;
                border-radius: 6px; padding: 4px;
            }
            QPushButton:hover { background-color: #404040; border: 2px solid #6b5a8e; }
            QPushButton:pressed { background-color: #3a324a; border: 2px solid #b29ae7; }
        """)
        self._btn_history.clicked.connect(self.history_requested.emit)

        actions_group = QWidget()
        actions_group.setStyleSheet("background: transparent; border: none;")
        actions_layout = QHBoxLayout(actions_group)
        actions_layout.setContentsMargins(0, 0, 0, 0)
        actions_layout.setSpacing(4)
        actions_layout.setAlignment(Qt.AlignmentFlag.AlignVCenter)
        actions_layout.addWidget(self._btn_history, 0, Qt.AlignmentFlag.AlignVCenter)
        actions_layout.addWidget(self._btn_clear, 0, Qt.AlignmentFlag.AlignVCenter)

        # View · one mode chip · (N) — Size-popup language like Clips Manager
        self._view_chrome = ViewModeChrome(
            toolbar,
            initial_mode=self._view_mode,
            dense=COMFORT,
        )
        self._lbl_view = self._view_chrome.lbl_view
        self._view_toggle_pill = self._view_chrome.toggle_pill
        self._btn_view_grid = self._view_chrome.btn_view_grid
        self._btn_view_list = self._view_chrome.btn_view_list
        self._count_label = self._view_chrome.lbl_count
        self._toggle_style_active = self._view_chrome.toggle_style_active
        self._toggle_style_inactive = self._view_chrome.toggle_style_inactive
        self._view_chrome.mode_changed.connect(self._set_view_mode)
        self._view_chrome.add_to_layout(tool_layout)

        tool_layout.addStretch()
        tool_layout.addWidget(actions_group, 0, Qt.AlignmentFlag.AlignVCenter)
        toolbar_row.addWidget(toolbar)
        queue_page_layout.addLayout(toolbar_row)

        self._list_container = QFrame()
        self._list_container.setObjectName("queueListContainer")
        self._list_container.setStyleSheet(ut.queue_list_panel_stylesheet())
        list_outer = QVBoxLayout(self._list_container)
        list_outer.setContentsMargins(8, 8, 8, 8)
        list_outer.setSpacing(10)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QFrame.NoFrame)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(_SCROLL_STYLE)
        from steempeg.ui.widgets.vertical_scrollbar import (
            ensure_steempg_vertical_scrollbar,
            queue_scrollbar_chrome,
        )

        ensure_steempg_vertical_scrollbar(
            self._scroll, chrome=queue_scrollbar_chrome()
        )
        self._scroll.verticalScrollBar().valueChanged.connect(self._on_queue_scroll)

        self._list_host = QueueListHost()
        self._list_host.dropped_at_end.connect(self._on_drop_at_end)
        self._list_layout = QVBoxLayout(self._list_host)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(10)

        self._grid_host = QWidget()
        self._grid_host.setObjectName("queueGridHost")
        self._grid_outer = QHBoxLayout(self._grid_host)
        self._grid_outer.setContentsMargins(0, 0, 0, 0)
        self._grid_outer.setSpacing(0)
        self._grid_outer.addStretch(1)

        self._grid_inner = QWidget()
        self._grid_inner.setObjectName("queueGridInner")
        self._grid_layout = QGridLayout(self._grid_inner)
        self._grid_layout.setContentsMargins(0, 0, 0, 0)
        self._grid_layout.setHorizontalSpacing(_GRID_GAP)
        self._grid_layout.setVerticalSpacing(_GRID_GAP)
        self._grid_layout.setAlignment(Qt.AlignRight | Qt.AlignTop)
        self._grid_outer.addWidget(self._grid_inner, 0, Qt.AlignTop)

        self._content_stack = _QueueScrollContent()
        self._content_stack.setObjectName("queueScrollContent")
        self._content_stack.setAcceptDrops(True)
        self._drag_animator = QueueDragAnimator(
            lambda: list(self._card_widgets),
            lambda: self._view_mode,
            self._list_layout.spacing(),
            _MIME_JOB_ID,
            self._commit_drag_order,
            self,
        )
        self._content_stack_layout = QVBoxLayout(self._content_stack)
        self._content_stack_layout.setContentsMargins(0, 0, 0, 0)
        self._content_stack_layout.addWidget(self._list_host)
        self._content_stack_layout.addWidget(self._grid_host)
        is_grid = self._view_mode == "grid"
        self._list_host.setVisible(not is_grid)
        self._grid_host.setVisible(is_grid)

        self._empty_center = QWidget()
        self._empty_center.setObjectName("queueEmptyCenter")
        empty_center_layout = QVBoxLayout(self._empty_center)
        empty_center_layout.setContentsMargins(12, 24, 12, 24)
        empty_center_layout.setSpacing(0)

        self._empty_panel = QFrame()
        self._empty_panel.setObjectName("queueEmptyPanel")
        self._empty_panel.setStyleSheet(_EMPTY_PANEL_STYLE)
        self._empty_panel.setMaximumWidth(300)
        self._empty_panel.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)
        empty_panel_layout = QVBoxLayout(self._empty_panel)
        empty_panel_layout.setContentsMargins(16, 14, 16, 12)
        empty_panel_layout.setSpacing(6)
        empty_panel_layout.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self._empty_label = QLabel("Queue is empty")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(False)
        self._empty_hint = QLabel(
            "Right-click a clip in the library<br>"
            "and choose <b>Add to queue</b> to build<br>"
            "a batch render."
        )
        self._empty_hint.setTextFormat(Qt.TextFormat.RichText)
        self._empty_hint.setWordWrap(False)
        self._empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        for lbl in (self._empty_label, self._empty_hint):
            lbl.setStyleSheet(
                f"color: #8a8a8a; font-size: 12px; border: none; background: transparent; {_FONT}"
            )
            lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        self._empty_label.setStyleSheet(
            f"color: #c4b5e8; font-size: 14px; font-weight: bold; border: none;"
            f" background: transparent; {_FONT}"
        )

        self._empty_dismiss_chk = SteempegCheckBox("Don't show again")
        self._empty_dismiss_chk.toggled.connect(self._on_empty_hint_dismiss_toggled)

        empty_panel_layout.addWidget(self._empty_label)
        empty_panel_layout.addWidget(self._empty_hint)
        empty_panel_layout.addSpacing(6)
        empty_panel_layout.addWidget(self._empty_dismiss_chk, 0, Qt.AlignmentFlag.AlignCenter)

        empty_center_layout.addStretch(1)
        empty_center_layout.addWidget(self._empty_panel, 0, Qt.AlignmentFlag.AlignHCenter)
        empty_center_layout.addStretch(2)

        self._content_stack_layout.addWidget(self._empty_center)
        self._empty_center.hide()

        self._scroll.setWidget(self._content_stack)
        list_outer.addWidget(self._scroll, 1)

        queue_page_layout.addWidget(self._list_container, 1)
        outer.addWidget(self._pages, 1)

        self._scroll.viewport().installEventFilter(self)

        # 0 while closed — app.py raises this only when the queue pane is open,
        # so a nested minWidth cannot crush Clips Manager via main_splitter.
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)

    def eventFilter(self, obj, event):
        if obj == self._scroll.viewport() and event.type() == QEvent.Type.Resize:
            if self._view_mode == "grid" and (self._jobs or self._peek_ghosts):
                self._relayout_grid_cards()
            elif self._view_mode == "list" and (self._card_widgets or self._peek_ghosts):
                # Defer until list layout has applied the new viewport width to cards.
                QTimer.singleShot(0, self._refresh_list_card_widths)
        return super().eventFilter(obj, event)

    def _refresh_list_card_widths(self) -> None:
        if self._view_mode != "list":
            return
        vw = max(1, self._scroll.viewport().width())
        max_w = max(80, vw - 4)
        for card in list(self._card_widgets) + list(self._peek_ghosts):
            try:
                card.setMaximumWidth(max_w)
            except RuntimeError:
                continue
            if isinstance(card, QueueJobCard):
                card._compact_level = -1
                card._adapt_to_width()

    def _set_view_mode(self, mode: str) -> None:
        if mode not in ("list", "grid") or mode == self._view_mode:
            return
        self._view_mode = mode
        chrome = getattr(self, "_view_chrome", None)
        if chrome is not None:
            chrome.set_mode(mode, emit=False)
        else:
            self._sync_view_toggle_buttons()
        self.view_mode_changed.emit(mode)
        self._rebuild_cards()

    def _sync_view_toggle_buttons(self) -> None:
        chrome = getattr(self, "_view_chrome", None)
        if chrome is not None:
            chrome.set_mode(self._view_mode, emit=False)
            return
        active = getattr(self, "_toggle_style_active", None) or _QUEUE_TOGGLE_ACTIVE
        inactive = getattr(self, "_toggle_style_inactive", None) or _QUEUE_TOGGLE_INACTIVE
        if self._view_mode == "list":
            self._btn_view_list.setStyleSheet(active)
            self._btn_view_grid.setStyleSheet(inactive)
        else:
            self._btn_view_list.setStyleSheet(inactive)
            self._btn_view_grid.setStyleSheet(active)

    def _show_active_host(self) -> None:
        is_grid = self._view_mode == "grid"
        self._list_host.setVisible(not is_grid)
        self._grid_host.setVisible(is_grid)

    def _norm_clip(self, path: str) -> str:
        return os.path.normcase(os.path.normpath(path or ""))

    def _peek_payload(self, clip_path: str):
        """UI-thread snapshot for the job Add to queue would create (built off-thread)."""
        app = getattr(self, "_app", None)
        if app is None:
            return None
        try:
            from steempeg.ui.render_job_builder import collect_queue_add_payload

            return collect_queue_add_payload(app, clip_path)
        except Exception:
            logging.debug("Add-to-queue peek: payload failed for %s", clip_path, exc_info=True)
            return None

    def _cached_peek_job(self, norm: str) -> RenderJob | None:
        hit = self._peek_job_cache.get(norm)
        if hit is None:
            return None
        stamp, job = hit
        if time.monotonic() - stamp > _PEEK_JOB_CACHE_S:
            self._peek_job_cache.pop(norm, None)
            return None
        return job

    def _make_peek_ghost(self, clip_path: str, job: RenderJob | None) -> QWidget:
        grid = self._view_mode == "grid"
        d = self._density
        if job is not None:
            job.queue_index = int(self._peek_index_by_norm.get(self._norm_clip(clip_path), 0))
        return _QueueAddPeekGhost(
            clip_path,
            grid=grid,
            cache_dir=self._queue_cache_dir(),
            title=self._peek_title_for_clip(clip_path),
            thumb_w=d.queue_thumb_w,
            thumb_h=d.queue_thumb_h,
            job=job,
            jobs=self._jobs,
            dense=d,
            parent=self._grid_inner if grid else self._list_host,
        )

    def _start_peek_worker(self, payloads) -> None:
        from steempeg.ui.queue_add_worker import QueuePeekWorker

        self._stop_peek_worker()
        worker = QueuePeekWorker(payloads, parent=self)
        worker.job_ready.connect(self._on_peek_job_ready)
        self._peek_worker = worker
        worker.start()

    def _stop_peek_worker(self) -> None:
        worker = self._peek_worker
        self._peek_worker = None
        if worker is None:
            return
        worker.requestInterruption()
        if worker.isRunning():
            # Never drop a running QThread — park it until it exits.
            self._peek_stale_workers.append(worker)
            worker.finished.connect(lambda w=worker: self._forget_peek_worker(w))
        else:
            worker.deleteLater()

    def _forget_peek_worker(self, worker) -> None:
        try:
            self._peek_stale_workers.remove(worker)
        except ValueError:
            pass
        worker.deleteLater()

    def _on_peek_job_ready(self, clip_path: str, job) -> None:
        norm = self._norm_clip(clip_path)
        self._peek_job_cache[norm] = (time.monotonic(), job)
        if self.sender() is not self._peek_worker:
            return
        old = self._peek_ghost_by_norm.get(norm)
        if old is None or old not in self._peek_ghosts:
            return
        new = self._make_peek_ghost(clip_path, job)
        self._peek_ghosts[self._peek_ghosts.index(old)] = new
        self._peek_ghost_by_norm[norm] = new
        if self._view_mode == "grid":
            stop_card_peek_pulse(old)
            _dispose_queue_card(old)
            self._relayout_grid_cards()
        else:
            layout = self._list_layout
            at = layout.indexOf(old)
            stop_card_peek_pulse(old)
            _dispose_queue_card(old)
            if at >= 0:
                layout.insertWidget(at, new)
            else:
                layout.addWidget(new)
            QTimer.singleShot(0, self._refresh_list_card_widths)
        new.show()

    def _peek_title_for_clip(self, clip_path: str) -> str:
        raw_path = str(clip_path or "")
        if raw_path and os.path.isfile(raw_path):
            app = getattr(self, "_app", None)
            resolver = getattr(app, "_resolved_rendered_meta", None) if app is not None else None
            if callable(resolver):
                try:
                    title, _icon, _thumb, _unknown, _game = resolver(
                        raw_path, os.path.basename(raw_path)
                    )
                    if str(title or "").strip():
                        return str(title).strip()
                except Exception:
                    pass
        folder = os.path.basename(raw_path.rstrip("\\/")) or "Clip"
        try:
            from steempeg.core.rendered_media import parse_app_id_from_clip_folder
            from steempeg.core import games
        except Exception:
            return folder
        app_id = parse_app_id_from_clip_folder(folder)
        if not app_id:
            return folder

        def _usable(name: object) -> str | None:
            text = str(name or "").strip()
            if not text or text.startswith("Unknown Game"):
                return None
            return text

        for job in self._jobs:
            other = parse_app_id_from_clip_folder(
                os.path.basename(str(getattr(job, "clip_path", "") or ""))
            )
            if other == app_id:
                found = _usable(getattr(job, "game_name", ""))
                if found:
                    return found
        walk = self
        while walk is not None:
            getter = getattr(walk, "get_game_name", None)
            if callable(getter):
                try:
                    found = _usable(getter(app_id, allow_fetch=False))
                except TypeError:
                    found = _usable(getter(app_id))
                except Exception:
                    found = None
                if found:
                    return found
            cache = getattr(walk, "game_names_cache", None)
            if isinstance(cache, dict):
                found = _usable(cache.get(str(app_id)))
                if found:
                    return found
            ctrl = getattr(walk, "_controller", None)
            app = getattr(ctrl, "_app", None) if ctrl is not None else None
            if app is not None:
                getter = getattr(app, "get_game_name", None)
                if callable(getter):
                    try:
                        found = _usable(getter(app_id, allow_fetch=False))
                    except Exception:
                        found = None
                    if found:
                        return found
                cache = getattr(app, "game_names_cache", None)
                if isinstance(cache, dict):
                    found = _usable(cache.get(str(app_id)))
                    if found:
                        return found
            try:
                walk = walk.parentWidget()
            except RuntimeError:
                break
        try:
            for top in QApplication.topLevelWidgets():
                getter = getattr(top, "get_game_name", None)
                if not callable(getter):
                    continue
                found = _usable(getter(app_id, allow_fetch=False))
                if found:
                    return found
                cache = getattr(top, "game_names_cache", None)
                if isinstance(cache, dict):
                    found = _usable(cache.get(str(app_id)))
                    if found:
                        return found
        except RuntimeError:
            pass
        found = _usable(games.find_local_steam_game_name(app_id))
        return found or folder

    def _on_queue_scroll(self, value: int) -> None:
        if self._applying_scroll or self._add_peek_key is not None:
            return
        self._rest_vscroll = int(value)
        self._hold_rest_scroll = False

    def _capture_rest_for_peek(self) -> None:
        if self._peek_saved_v is not None:
            return
        try:
            value = int(self._scroll.verticalScrollBar().value())
        except RuntimeError:
            return
        self._peek_saved_v = value
        self._rest_vscroll = value

    def remember_rest_scroll(self) -> None:
        if self._add_peek_key is not None:
            return
        try:
            self._rest_vscroll = int(self._scroll.verticalScrollBar().value())
        except RuntimeError:
            pass

    def hold_scroll_position(self) -> None:
        """Freeze the current vertical scroll position across the next card rebuild."""
        if self._add_peek_key is not None:
            return
        try:
            self._rest_vscroll = int(self._scroll.verticalScrollBar().value())
        except RuntimeError:
            return
        self._hold_rest_scroll = True

    def _restore_held_scroll(self, target_v: int) -> None:
        if not self._hold_rest_scroll or self._add_peek_key is not None:
            return
        try:
            bar = self._scroll.verticalScrollBar()
            clamped = max(0, min(int(target_v), int(bar.maximum())))
        except RuntimeError:
            return
        self._set_vscroll(clamped)
        self._hold_rest_scroll = False

    def restore_rest_scroll(self) -> None:
        if self._add_peek_key is not None:
            return
        self._set_vscroll(self._rest_vscroll)

    def apply_wheel_delta(self, event) -> bool:
        """Scroll the queue from a wheel event that landed on another widget."""
        try:
            bar = self._scroll.verticalScrollBar()
        except RuntimeError:
            return False
        delta = int(event.angleDelta().y())
        if delta == 0:
            delta = int(event.pixelDelta().y())
        if delta == 0:
            return False
        self._set_vscroll(bar.value() - delta)
        return True

    def _set_vscroll(self, value: int) -> None:
        try:
            bar = self._scroll.verticalScrollBar()
        except RuntimeError:
            return
        self._applying_scroll = True
        try:
            bar.setValue(int(value))
        except RuntimeError:
            pass
        finally:
            self._applying_scroll = False

    def _scroll_to_peek_target(self, widget, *, to_end: bool = False) -> None:
        if widget is None:
            return

        def _go() -> None:
            if self._add_peek_key is None:
                return
            try:
                self._list_layout.activate()
                self._grid_layout.activate()
                self._list_host.updateGeometry()
                self._grid_inner.updateGeometry()
                self._content_stack.updateGeometry()
            except RuntimeError:
                return
            try:
                scroll_w = self._scroll.widget()
                if scroll_w is not None:
                    pos = widget.mapTo(scroll_w, QPoint(0, max(0, widget.height() // 2)))
                    self._applying_scroll = True
                    try:
                        self._scroll.ensureVisible(int(pos.x()), int(pos.y()), 8, 48)
                    finally:
                        self._applying_scroll = False
                self._applying_scroll = True
                try:
                    self._scroll.ensureWidgetVisible(widget, 8, 32)
                finally:
                    self._applying_scroll = False
                if to_end:
                    self._set_vscroll(self._scroll.verticalScrollBar().maximum())
            except RuntimeError:
                pass

        QTimer.singleShot(0, _go)
        QTimer.singleShot(32, _go)
        QTimer.singleShot(90, _go)

    def set_add_peek(self, clip_paths: list[str]) -> None:
        """Pulse existing cards and/or show a ghost for Add-to-queue hover."""
        paths = [p for p in clip_paths if p]
        key = tuple(self._norm_clip(p) for p in paths)
        if key == self._add_peek_key:
            return
        self.clear_add_peek(restore_scroll=False, restore_page=not key)
        if not key:
            return
        if self._page != "queue":
            self._peek_prev_page = self._page
            self.show_page("queue", remember=False)
        self._capture_rest_for_peek()
        self._add_peek_key = key
        queued_norms = {
            self._norm_clip(getattr(job, "clip_path", "")) for job in self._jobs
        }
        existing_focus = None
        for card in self._card_widgets:
            job = getattr(card, "_job", None)
            if job is None:
                continue
            if self._norm_clip(getattr(job, "clip_path", "")) in key:
                start_card_peek_pulse(card)
                if existing_focus is None:
                    existing_focus = card
        new_paths = [p for p in paths if self._norm_clip(p) not in queued_norms]
        if new_paths:
            self._empty_center.hide()
            if not self._jobs:
                self._peek_showed_host = True
            self._show_active_host()
            cache_dir = self._queue_cache_dir()
            grid = self._view_mode == "grid"
            d = self._density
            host = self._grid_inner if grid else self._list_host
            shown = new_paths[:_PEEK_FULL_MAX]
            payloads = []
            for offset, path in enumerate(shown, start=1):
                norm = self._norm_clip(path)
                self._peek_index_by_norm[norm] = len(self._jobs) + offset
                job = self._cached_peek_job(norm)
                if job is None:
                    payload = self._peek_payload(path)
                    if payload is not None:
                        payloads.append(payload)
                ghost = self._make_peek_ghost(path, job)
                ghost.show()
                self._peek_ghosts.append(ghost)
                self._peek_ghost_by_norm[norm] = ghost
            if payloads:
                self._start_peek_worker(payloads)
            rest = len(new_paths) - len(shown)
            if rest > 0:
                more = _QueueAddPeekGhost(
                    "",
                    grid=grid,
                    cache_dir=cache_dir,
                    title=f"+{rest} more clip{'s' if rest != 1 else ''}",
                    thumb_w=d.queue_thumb_w,
                    thumb_h=d.queue_thumb_h,
                    parent=host,
                )
                more.show()
                self._peek_ghosts.append(more)
            if grid:
                self._relayout_grid_cards()
            else:
                layout = self._list_layout
                stretch_at = -1
                for i in range(layout.count()):
                    item = layout.itemAt(i)
                    if item is not None and item.spacerItem() is not None:
                        stretch_at = i
                        break
                for ghost in self._peek_ghosts:
                    if stretch_at >= 0:
                        layout.insertWidget(stretch_at, ghost)
                        stretch_at += 1
                    else:
                        layout.addWidget(ghost)
                if stretch_at < 0:
                    layout.addStretch()
                QTimer.singleShot(0, self._refresh_list_card_widths)
        # New clip → ghost at insert point. Already queued → blinking card.
        if self._peek_ghosts:
            self._scroll_to_peek_target(
                self._peek_ghosts[0],
                to_end=self._view_mode != "grid",
            )
        elif existing_focus is not None:
            self._scroll_to_peek_target(existing_focus, to_end=False)

    def clear_add_peek(self, *, restore_scroll: bool = True, restore_page: bool = True) -> None:
        if restore_page and self._peek_prev_page:
            prev, self._peek_prev_page = self._peek_prev_page, None
            self.show_page(prev, remember=False)
        if self._add_peek_key is None and not self._peek_ghosts:
            for card in self._card_widgets:
                stop_card_peek_pulse(card)
            if restore_scroll:
                self._restore_peek_scroll()
            return
        self._add_peek_key = None
        self._stop_peek_worker()
        for card in self._card_widgets:
            stop_card_peek_pulse(card)
        for ghost in self._peek_ghosts:
            stop_card_peek_pulse(ghost)
            _dispose_queue_card(ghost)
        self._peek_ghosts = []
        self._peek_ghost_by_norm = {}
        self._peek_index_by_norm = {}
        if self._peek_showed_host and not self._jobs:
            self._peek_showed_host = False
            self._list_host.hide()
            self._grid_host.hide()
            if not self._empty_hint_dismissed:
                self._empty_center.show()
        self._peek_showed_host = False
        if restore_scroll:
            self._restore_peek_scroll()

    def _restore_peek_scroll(self) -> None:
        saved = self._peek_saved_v
        if saved is None:
            return
        self._rest_vscroll = int(saved)
        self._set_vscroll(saved)
        self._peek_saved_v = None
        self._hold_rest_scroll = True

    def _grid_column_count(self) -> int:
        viewport_w = max(1, self._scroll.viewport().width())
        return max(1, viewport_w // (_GRID_CARD_W + _GRID_GAP))

    def _relayout_grid_cards(self) -> None:
        cards = list(self._card_widgets) + list(self._peek_ghosts)
        if self._view_mode != "grid" or not cards:
            return
        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            if item.widget():
                item.widget().setParent(self._grid_inner)
        cols = self._grid_column_count()
        for index, card in enumerate(cards):
            row, col = divmod(index, cols)
            self._grid_layout.addWidget(card, row, col)
        rows_used = (len(cards) + cols - 1) // cols
        self._grid_layout.setRowStretch(rows_used, 1)

    def _queue_cache_dir(self) -> str:
        return getattr(self, "cache_dir", None) or os.path.join(get_save_directory(), "cache")

    def _make_card(self, job: RenderJob, selected: bool):
        cache_dir = self._queue_cache_dir()
        if self._view_mode == "grid":
            return QueueGridJobCard(
                job, selected=selected, cache_dir=cache_dir, dense=self._density
            )
        d = self._density
        return QueueJobCard(
            job,
            selected=selected,
            cache_dir=cache_dir,
            jobs=self._jobs,
            thumb_w=d.queue_thumb_w,
            thumb_h=d.queue_thumb_h,
            dense=d,
        )

    def set_hover_hosted(self, hosted: bool) -> None:
        """Hover overlay has no in-panel splitter gutter — the handle sits outside."""
        self._hover_hosted = bool(hosted)
        self._apply_splitter_gutter()
        self._btn_pin.setVisible(self._hover_hosted)
        if not self._hover_hosted and self._btn_pin.isChecked():
            self._btn_pin.setChecked(False)

    def _on_pin_toggled(self, pinned: bool) -> None:
        self._btn_pin.setToolTip("Unpin panel" if pinned else "Pin panel open")
        self.pin_toggled.emit(bool(pinned))

    def is_pinned(self) -> bool:
        return self._btn_pin.isChecked()

    def _show_add_tab_menu(self) -> None:
        menu = QMenu(self._btn_add_tab)
        menu.setStyleSheet(ut.logs_menu_stylesheet())
        is_open = not self._deletor_tab.isHidden()
        act = menu.addAction(f"{'−' if is_open else '+'}  {_DELETOR_TAB_LABEL}")
        pos = self._btn_add_tab.mapToGlobal(QPoint(0, self._btn_add_tab.height()))
        if menu.exec(pos) is act:
            self.set_smart_deletor_open(not is_open)

    def smart_deletor_panel(self):
        return self._smart_deletor

    def is_smart_deletor_open(self) -> bool:
        return not self._deletor_tab.isHidden()

    def set_smart_deletor_open(self, open_: bool, *, activate: bool = True) -> None:
        was_open = not self._deletor_tab.isHidden()
        if open_:
            if self._smart_deletor is None:
                from steempeg.ui.smart_deletor_panel import SmartDeletorPanel

                self._smart_deletor = SmartDeletorPanel()
                self._smart_deletor.apply_density(self._density)
                self._pages.addWidget(self._smart_deletor)
                self.smart_deletor_created.emit(self._smart_deletor)
            self._deletor_tab.show()
            if activate:
                self.show_page("smart_deletor")
        else:
            self._deletor_tab.hide()
            self.show_page("queue")
        if was_open != open_:
            self.smart_deletor_open_changed.emit(open_)

    def show_page(self, page: str, *, remember: bool = True) -> None:
        if page == "smart_deletor" and self._smart_deletor is not None and not self._deletor_tab.isHidden():
            self._pages.setCurrentWidget(self._smart_deletor)
        else:
            page = "queue"
            self._pages.setCurrentWidget(self._queue_page)
        changed = page != self._page
        self._page = page
        self._tab.set_active(page == "queue")
        self._deletor_tab.set_active(page == "smart_deletor")
        if remember:
            self._peek_prev_page = None
            if changed:
                self.page_changed.emit(page)

    def current_page(self) -> str:
        return self._page

    def set_splitter_gutter_side(self, side: str) -> None:
        """Put the handle gutter on the player-facing edge (``left`` or ``right``)."""
        self._gutter_on_left = str(side or "left").strip().lower() != "right"
        self._apply_splitter_gutter()

    def _apply_splitter_gutter(self) -> None:
        if getattr(self, "_outer_layout", None) is None:
            return
        gutter = 0 if getattr(self, "_hover_hosted", False) else _SPLITTER_GUTTER
        if getattr(self, "_gutter_on_left", True):
            self._outer_layout.setContentsMargins(
                gutter, 0, 0, RENDER_QUEUE_BOTTOM_INSET
            )
        else:
            self._outer_layout.setContentsMargins(
                0, 0, gutter, RENDER_QUEUE_BOTTOM_INSET
            )

    def apply_density(self, dense: UiDensity) -> None:
        """Shrink queue chrome for Deck-class windows; rebuild list cards if thumbs change."""
        prev = self._density
        self._density = dense
        self._tab.set_label(tab_label("queue", dense))
        self._tab.apply_density(dense)
        self._deletor_tab.apply_density(dense)
        self._btn_add_tab.setFixedSize(dense.add_tab_size, dense.add_tab_size)
        self._btn_add_tab.setStyleSheet(ut.add_library_panel_button_stylesheet(dense))
        self._btn_pin.setFixedSize(dense.add_tab_size, dense.add_tab_size)
        self._btn_pin.setStyleSheet(ut.queue_pin_button_stylesheet(dense))
        self._tool_layout.setContentsMargins(dense.queue_tool_pad_h, 4, dense.queue_tool_pad_h, 4)
        self._tool_layout.setSpacing(6 if dense.compact else 8)
        chrome = getattr(self, "_view_chrome", None)
        if chrome is not None:
            chrome.set_mode(self._view_mode, emit=False)
            chrome.apply_density(dense)
            self._toggle_style_active = chrome.toggle_style_active
            self._toggle_style_inactive = chrome.toggle_style_inactive
        if hasattr(self, "_toolbar") and self._toolbar is not None:
            self._toolbar.setStyleSheet(
                toolbar_mega_pill_style(dense, object_name="queueToolbar")
            )
        clear_r = 6
        self._btn_clear.setFixedHeight(dense.queue_btn_h)
        self._btn_clear.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            self._btn_clear.setStyleSheet(
                ut.toolbar_text_button_stylesheet(
                    radius=clear_r,
                    font_px=dense.footer_font,
                    height=dense.queue_btn_h,
                )
            )
        else:
            self._btn_clear.setStyleSheet(f"""
            QPushButton {{
                background-color: #383838; color: #e0e0e0; border: 2px solid #4a4a4a;
                border-radius: {clear_r}px; padding: 2px 10px; font-size: {dense.footer_font}px;
                font-weight: bold;
                font-family: {tok.FONT_APP};
            }}
            QPushButton:hover {{ background-color: #404040; color: #ffffff; border: 2px solid #6b5a8e; }}
            QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #b29ae7; }}
            QPushButton:disabled {{ background-color: #262626; color: #5a5a5a; border: 2px solid #333333; }}
        """)
        self._btn_history.setFixedSize(dense.queue_btn_h, dense.queue_btn_h)
        hist_r = 6
        icon_sz = max(12, min(16, dense.queue_btn_h - 15))
        self._btn_history.setIcon(load_icon("history.png", icon_sz))
        self._btn_history.setIconSize(QSize(icon_sz, icon_sz))
        clear_icon_sz = max(11, min(14, dense.queue_btn_h - 17))
        self._btn_clear.setIcon(load_icon("clear.png", clear_icon_sz))
        self._btn_clear.setIconSize(QSize(clear_icon_sz, clear_icon_sz))
        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            self._btn_history.setStyleSheet(
                ut.toolbar_icon_button_stylesheet(radius=hist_r, height=dense.queue_btn_h)
            )
        else:
            self._btn_history.setStyleSheet(f"""
            QPushButton {{
                background-color: #383838; color: #ffffff; border: 2px solid #444444;
                border-radius: {hist_r}px; padding: 2px;
            }}
            QPushButton:hover {{ background-color: #404040; border: 2px solid #6b5a8e; }}
            QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #b29ae7; }}
        """)
        clear_font = self._btn_clear.font()
        clear_font.setPixelSize(dense.footer_font)
        self._btn_clear.setFont(clear_font)
        self._empty_panel.setMaximumWidth(dense.queue_empty_w)
        # Keep the same gutter as comfort desktop — compact used to zero this and
        # glue the queue flush against the splitter handle (esp. Linux).
        self._apply_splitter_gutter()
        if chrome is None:
            self._sync_view_toggle_buttons()
        deletor = getattr(self, "_smart_deletor", None)
        if deletor is not None and hasattr(deletor, "apply_density"):
            deletor.apply_density(dense)
        if (
            prev.queue_thumb_w != dense.queue_thumb_w
            or prev.queue_thumb_h != dense.queue_thumb_h
        ) and self._view_mode == "list" and self._jobs:
            # Debounce — live resize can step thumb size several times in a row.
            if not hasattr(self, "_thumb_rebuild_timer"):
                self._thumb_rebuild_timer = QTimer(self)
                self._thumb_rebuild_timer.setSingleShot(True)
                self._thumb_rebuild_timer.setInterval(150)
                self._thumb_rebuild_timer.timeout.connect(self._rebuild_cards_after_thumb_change)
            self._thumb_rebuild_timer.start()

    def _rebuild_cards_after_thumb_change(self) -> None:
        if self._view_mode == "list" and self._jobs:
            self._rebuild_cards()

    def _wire_card(self, card) -> None:
        card.clicked.connect(self._on_card_clicked)
        card.go_to_clip_requested.connect(self.job_go_to_clip_requested.emit)
        card.remove_requested.connect(self.job_remove_requested.emit)
        card.dropped_on.connect(self._on_card_drop)
        card.drag_started.connect(self._drag_animator.begin)
        card.drag_finished.connect(lambda _job_id: self._drag_animator.end())

    def _commit_drag_order(self, source_id: str, order: list) -> None:
        """Turns the order shown at drop time into a queue reorder, then snaps cards to the real order."""
        request = build_reorder_request(source_id, order, self._jobs)
        if request is not None:
            kind, anchor = request
            if kind == "before":
                self.job_reorder_requested.emit(source_id, anchor)
            else:
                self.job_reorder_after_requested.emit(source_id, anchor)
        self._reorder_cards_in_place(self._jobs)

    def _reorder_cards_in_place(self, jobs: list) -> bool:
        """Moves existing cards into ``jobs`` order without rebuilding them; False when the card set differs."""
        by_id = {c._job_id: c for c in self._card_widgets}
        ids = [j.id for j in jobs]
        if len(ids) != len(by_id) or set(ids) != set(by_id):
            return False
        cards = [by_id[job_id] for job_id in ids]
        self._card_widgets = cards
        if self._view_mode == "grid":
            self._relayout_grid_cards()
        else:
            for card in cards:
                self._list_layout.removeWidget(card)
            for index, card in enumerate(cards):
                self._list_layout.insertWidget(index, card)
            self._list_layout.invalidate()
            self._list_layout.activate()
        return True

    def set_empty_hint_dismissed(self, dismissed: bool) -> None:
        self._empty_hint_dismissed = bool(dismissed)
        self._empty_dismiss_chk.blockSignals(True)
        self._empty_dismiss_chk.setChecked(self._empty_hint_dismissed)
        self._empty_dismiss_chk.blockSignals(False)
        if not self._jobs:
            self._rebuild_cards()

    def _on_empty_hint_dismiss_toggled(self, checked: bool) -> None:
        self._empty_hint_dismissed = bool(checked)
        self.empty_hint_dismissed_changed.emit(self._empty_hint_dismissed)
        if not self._jobs:
            self._rebuild_cards()

    def _clear_cards(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                _dispose_queue_card(w)

        while self._grid_layout.count():
            item = self._grid_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                _dispose_queue_card(w)

        self._card_widgets.clear()

    def _rebuild_cards(self) -> None:
        jobs = list(self._jobs)
        selected = self._selected_id
        peek_key = self._add_peek_key
        peek_paths = list(peek_key) if peek_key else []
        self.clear_add_peek(restore_scroll=False)
        prev_applying = self._applying_scroll
        self._applying_scroll = True
        try:
            self._clear_cards()
        finally:
            self._applying_scroll = prev_applying
        self._show_active_host()

        if not jobs:
            self._list_host.hide()
            self._grid_host.hide()
            if not self._empty_hint_dismissed:
                self._empty_center.show()
            else:
                self._empty_center.hide()
            if peek_paths:
                self.set_add_peek(peek_paths)
            return

        self._empty_center.hide()
        self._show_active_host()
        for job in jobs:
            card = self._make_card(job, selected=(job.id == selected))
            self._wire_card(card)
            self._card_widgets.append(card)

        if self._view_mode == "grid":
            self._relayout_grid_cards()
        else:
            for card in self._card_widgets:
                self._list_layout.addWidget(card)
            self._list_layout.addStretch()
            QTimer.singleShot(0, self._refresh_list_card_widths)

        if self._hold_rest_scroll:
            target_v = self._rest_vscroll
            self._set_vscroll(target_v)
            QTimer.singleShot(0, lambda v=target_v: self._restore_held_scroll(v))
        else:
            self._scroll_to_selected()
        if peek_paths:
            self.set_add_peek(peek_paths)

    def _clear_drop_highlights(self) -> None:
        for card in self._card_widgets:
            card.set_drop_highlight(False)

    def _on_drop_at_end(self, source_id: str) -> None:
        last_queued = None
        for job in self._jobs:
            if job.status == JobStatus.QUEUED:
                last_queued = job
        if last_queued is None or last_queued.id == source_id:
            return
        self.job_reorder_after_requested.emit(source_id, last_queued.id)

    def refresh(self, jobs: list[RenderJob], selected_id: str | None = None) -> None:
        self._selected_id = selected_id
        chrome = getattr(self, "_view_chrome", None)
        if chrome is not None:
            chrome.set_count(len(jobs))
        else:
            self._count_label.setText(f"({len(jobs)})")
        self._btn_clear.setEnabled(len(jobs) > 0)
        self._jobs = list(jobs)

        if not jobs:
            self._rebuild_cards()
            return

        job_ids = [j.id for j in jobs]
        same_cards = (
            job_ids
            and job_ids == [c._job_id for c in self._card_widgets]
            and len(self._card_widgets) == len(jobs)
            and (
                (self._view_mode == "grid" and isinstance(self._card_widgets[0], QueueGridJobCard))
                or (self._view_mode == "list" and isinstance(self._card_widgets[0], QueueJobCard))
            )
        )
        same_kind = bool(self._card_widgets) and (
            (self._view_mode == "grid" and isinstance(self._card_widgets[0], QueueGridJobCard))
            or (self._view_mode == "list" and isinstance(self._card_widgets[0], QueueJobCard))
        )
        if not same_cards and same_kind and not self._peek_ghosts:
            same_cards = self._reorder_cards_in_place(jobs)
        if same_cards:
            for card, job in zip(self._card_widgets, jobs):
                if isinstance(card, QueueJobCard):
                    card.apply_job(job, selected=(job.id == selected_id), jobs=jobs)
                else:
                    card.apply_job(job, selected=(job.id == selected_id))
            self._scroll_to_selected()
            return

        self._rebuild_cards()

    def clear_selection(self) -> None:
        """Drop the purple selection ring without rebuilding cards."""
        self._selected_id = None
        for card in self._card_widgets:
            card.set_selected(False)

    def patch_job_trim(self, job: RenderJob) -> None:
        """Lightweight trim-line update for one queue card (no full rebuild)."""
        for card in self._card_widgets:
            if card._job_id != job.id:
                continue
            if hasattr(card, "_trim_label"):
                trim_text = format_job_trim(job.settings)
                has_trim = job_has_trim(job.settings)
                card._trim_label.setText(trim_text)
                card._trim_label.setToolTip(
                    format_job_trim_details(job.settings) if has_trim else ""
                )
                card._trim_label.setVisible(has_trim)
            break

    def _scroll_to_selected(self) -> None:
        if self._add_peek_key is not None:
            return
        if self._hold_rest_scroll:
            self._set_vscroll(self._rest_vscroll)
            return
        if not self._selected_id:
            return
        for card in self._card_widgets:
            if card._job_id == self._selected_id:
                self._applying_scroll = True
                try:
                    self._scroll.ensureWidgetVisible(card)
                except RuntimeError:
                    pass
                finally:
                    self._applying_scroll = False
                break

    def _on_card_drop(self, source_id: str, target_id: str) -> None:
        self._clear_drop_highlights()
        self.job_reorder_requested.emit(source_id, target_id)

    def _on_card_clicked(self, job_id: str) -> None:
        app = getattr(self, "_app", None)
        if app is not None and getattr(app, "_clips_scan_active", False):
            if hasattr(app, "set_status"):
                app.set_status("Library is still loading — Queue is locked.")
            return
        # Re-click only if this job is selected AND its media is actually up.
        if job_id and app is not None and job_id == getattr(app, "_selected_queue_job_id", None):
            job = None
            if hasattr(app, "render_queue"):
                job = app.render_queue.get(job_id)
            path = job.clip_path if job is not None else None
            playing = False
            if path and hasattr(app, "_is_clip_actively_previewing"):
                try:
                    playing = bool(app._is_clip_actively_previewing(path))
                except Exception:
                    playing = False
            if playing and job_id == getattr(self, "_selected_id", None):
                return
        self._selected_id = job_id
        for card in self._card_widgets:
            card.set_selected(card._job_id == job_id)
        self.job_selected.emit(job_id)

    def _refresh_queue_card_chrome(self) -> None:
        """Re-tint list/grid job cards after Visual theme change."""
        for card in self._card_widgets:
            if hasattr(card, "apply_ui_theme_chrome"):
                card.apply_ui_theme_chrome()
            elif hasattr(card, "_apply_card_style"):
                card._apply_card_style()

    def apply_ui_theme_chrome(self) -> None:
        """Re-tint queue chrome after Settings → Visual theme change."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.ui_density import toolbar_mega_pill_style

        dense = getattr(self, "_density", COMFORT)

        box = getattr(self, "_list_container", None)
        if box is not None:
            box.setStyleSheet(ut.queue_list_panel_stylesheet())

        scroll = getattr(self, "_scroll", None)
        if scroll is not None:
            from steempeg.ui.widgets.vertical_scrollbar import (
                ensure_steempg_vertical_scrollbar,
                queue_scrollbar_chrome,
            )

            ensure_steempg_vertical_scrollbar(
                scroll, chrome=queue_scrollbar_chrome()
            )

        for tab in (getattr(self, "_tab", None), getattr(self, "_deletor_tab", None)):
            if tab is not None and hasattr(tab, "_apply_style"):
                tab._apply_style()
        deletor = getattr(self, "_smart_deletor", None)
        if deletor is not None:
            deletor.apply_ui_theme_chrome()
        add_btn = getattr(self, "_btn_add_tab", None)
        if add_btn is not None:
            add_btn.setStyleSheet(ut.add_library_panel_button_stylesheet(dense))
        pin_btn = getattr(self, "_btn_pin", None)
        if pin_btn is not None:
            pin_btn.setStyleSheet(ut.queue_pin_button_stylesheet(dense))

        toolbar = getattr(self, "_toolbar", None)
        if toolbar is not None:
            toolbar.setStyleSheet(
                toolbar_mega_pill_style(dense, object_name="queueToolbar")
            )

        chrome = getattr(self, "_view_chrome", None)
        if chrome is not None:
            chrome.apply_density(dense)
            self._toggle_style_active = chrome.toggle_style_active
            self._toggle_style_inactive = chrome.toggle_style_inactive
            chrome.sync_styles_from_mode()

        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            clear_r = 6
            self._btn_clear.setFixedHeight(dense.queue_btn_h)
            self._btn_clear.setSizePolicy(
                QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
            )
            self._btn_clear.setStyleSheet(
                ut.toolbar_text_button_stylesheet(
                    radius=clear_r,
                    font_px=dense.footer_font,
                    height=dense.queue_btn_h,
                )
            )
            hist_r = 6
            self._btn_history.setStyleSheet(
                ut.toolbar_icon_button_stylesheet(radius=hist_r, height=dense.queue_btn_h)
            )
        elif hasattr(self, "apply_density"):
            self.apply_density(dense)

        self._refresh_queue_card_chrome()
