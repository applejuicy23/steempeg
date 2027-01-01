"""Frameless Client Information dialog styled after the FFmpeg error card."""
from __future__ import annotations

import os
import threading
from typing import Callable, Sequence

from PySide6.QtCore import QObject, QTimer, Qt, Signal
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from shiboken6 import isValid

from steempeg.infra.client_info import (
    collect_client_info,
    format_client_info_text,
    format_display_summary,
)
from steempeg.infra.paths import get_resource_path
from steempeg.ui import ui_theme as ut
from steempeg.ui.icon_utils import primary_device_pixel_ratio
from steempeg.ui.ui_density import scaled_dialog_size
from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host
from steempeg.ui.widgets.vertical_scrollbar import (
    ensure_steempg_vertical_scrollbar,
    error_dialog_scrollbar_chrome,
)

_CHUPI_WIDTH = 260
_CHUPI_PIXMAP_CACHE: dict[float, QPixmap] = {}


def _chupi_pixmap() -> QPixmap:
    """HiDPI-cached artwork pixmap for the Client Information left column."""
    dpr = max(2.0, primary_device_pixel_ratio())
    cached = _CHUPI_PIXMAP_CACHE.get(dpr)
    if cached is not None:
        return QPixmap(cached)
    path = get_resource_path("typetypetech_chupi.png")
    if not os.path.isfile(path):
        return QPixmap()
    raw = QPixmap(path)
    if raw.isNull():
        return QPixmap()
    scaled = raw.scaledToWidth(
        int(round(_CHUPI_WIDTH * dpr)),
        Qt.TransformationMode.SmoothTransformation,
    )
    scaled.setDevicePixelRatio(dpr)
    _CHUPI_PIXMAP_CACHE[dpr] = scaled
    return QPixmap(scaled)


class _CollectorBridge(QObject):
    """Marshal background system-info results onto the dialog's UI thread."""

    ready = Signal(str)


def current_display_summary(parent=None) -> str:
    """Read current actual/logical resolution, DPR, Qt Live scale, and QT_SCALE_FACTOR."""
    screen = None
    if parent is not None and isValid(parent) and hasattr(parent, "screen"):
        try:
            screen = parent.screen()
        except Exception:
            screen = None
    if screen is None:
        screen = QGuiApplication.primaryScreen()

    qt_live_percent: int | None = None
    app = QGuiApplication.instance()
    ctrl = getattr(app, "native_interface_scale", None) if app is not None else None
    scale = getattr(ctrl, "scale", None) if ctrl is not None else None
    if scale is not None and getattr(scale, "percent", None) is not None:
        try:
            qt_live_percent = int(scale.percent)
        except (TypeError, ValueError):
            qt_live_percent = None

    qt_scale = os.environ.get("QT_SCALE_FACTOR", "").strip()
    if screen is not None:
        geo = screen.geometry()
        return format_display_summary(
            logical_width=geo.width(),
            logical_height=geo.height(),
            dpr=screen.devicePixelRatio(),
            qt_live_percent=qt_live_percent,
            qt_scale_factor=qt_scale,
        )
    return format_display_summary(
        logical_width=0,
        logical_height=0,
        qt_live_percent=qt_live_percent,
        qt_scale_factor=qt_scale,
    )


_current_display_summary = current_display_summary


class ClientInfoDialog(QDialog):
    """Show client OS, hardware, and media-engine details with one-click copy."""

    def __init__(
        self,
        parent=None,
        *,
        mpv_version: str = "",
        collector: Callable[[], Sequence[tuple[str, Sequence[tuple[str, str]]]]] | None = None,
        run_async: bool = True,
    ) -> None:
        super().__init__(parent)
        display_summary = _current_display_summary(parent)
        self._collector = collector or (
            lambda: collect_client_info(
                mpv_version=mpv_version,
                display_summary=display_summary,
            )
        )
        self._text = ""

        self.setObjectName("SteempegClientInfoDialog")
        self.setWindowTitle("Client Information")
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        w, h = scaled_dialog_size(1040, 680, parent=parent)
        self.setFixedSize(w, h)

        shell = QWidget(self)
        shell.setObjectName("RenderErrorShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        shell.setStyleSheet(ut.render_error_dialog_stylesheet())

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(shell)

        main_layout = QHBoxLayout(shell)
        main_layout.setContentsMargins(20, 20, 20, 20)
        main_layout.setSpacing(20)
        main_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        pic_label = QLabel()
        pixmap = _chupi_pixmap()
        if not pixmap.isNull():
            pic_label.setPixmap(pixmap)
        else:
            pic_label.setText("Pic\nnot found =(")
            pic_label.setStyleSheet("color: gray; font-size: 12px;")
        pic_label.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
        main_layout.addWidget(pic_label, 0, Qt.AlignmentFlag.AlignTop)

        content_layout = QVBoxLayout()
        content_layout.setSpacing(12)
        content_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        title_layout = QVBoxLayout()
        title_layout.setSpacing(4)
        title_lbl = QLabel("Client Information")
        title_lbl.setObjectName("AccentTitle")
        hint_lbl = QLabel(
            "System and runtime details for bug reports. Use Copy to share them on GitHub."
        )
        hint_lbl.setObjectName("ErrorHint")
        hint_lbl.setWordWrap(True)
        title_layout.addWidget(title_lbl)
        title_layout.addWidget(hint_lbl)
        content_layout.addLayout(title_layout)

        self._text_edit = QTextEdit()
        self._text_edit.setReadOnly(True)
        self._text_edit.setLineWrapMode(QTextEdit.LineWrapMode.NoWrap)
        self._text_edit.setText("Collecting system information…")
        ensure_steempg_vertical_scrollbar(
            self._text_edit, chrome=error_dialog_scrollbar_chrome()
        )
        content_layout.addWidget(self._text_edit, 1)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        self._btn_copy = QPushButton("Copy")
        self._btn_copy.setEnabled(False)
        self._btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        self._btn_copy.clicked.connect(self._copy_text)
        btn_layout.addWidget(self._btn_copy)

        btn_close = QPushButton("Close")
        btn_close.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_close.clicked.connect(self.accept)
        btn_layout.addWidget(btn_close)

        content_layout.addLayout(btn_layout)
        main_layout.addLayout(content_layout, 1)

        # Soft rounding via stylesheet only — QRegion masks look jagged.
        self.setStyleSheet((self.styleSheet() or "") + "QDialog { border-radius: 10px; }")

        def apply_ui_theme_chrome() -> None:
            """Live-retint if Settings switches theme while this dialog is open."""
            shell.setStyleSheet(ut.render_error_dialog_stylesheet())
            ensure_steempg_vertical_scrollbar(
                self._text_edit, chrome=error_dialog_scrollbar_chrome()
            )

        self.apply_ui_theme_chrome = apply_ui_theme_chrome  # type: ignore[attr-defined]

        self._bridge = _CollectorBridge(self)
        self._bridge.ready.connect(self._on_ready)
        self._live_scale_keep_centered = True
        self._centered_once = False
        center_dialog_on_host(self)

        if run_async:
            threading.Thread(target=self._run_collector, daemon=True).start()
        else:
            self._run_collector(emit_direct=True)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            center_dialog_on_host(self)

    def _run_collector(self, *, emit_direct: bool = False) -> None:
        try:
            text = format_client_info_text(self._collector())
        except Exception as exc:
            text = f"Could not collect client information: {exc}"
        if emit_direct:
            self._on_ready(text)
            return
        try:
            if isValid(self._bridge):
                self._bridge.ready.emit(text)
        except RuntimeError:
            pass

    def _on_ready(self, text: str) -> None:
        if not isValid(self):
            return
        self._text = text
        if isValid(self._text_edit):
            self._text_edit.setText(text)
        if isValid(self._btn_copy):
            self._btn_copy.setEnabled(bool(text))

    def _copy_text(self) -> None:
        if not self._text:
            return
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._text)
        self._btn_copy.setText("Copied!")
        QTimer.singleShot(1500, self._restore_copy_label)

    def _restore_copy_label(self) -> None:
        if isValid(self) and isValid(self._btn_copy):
            self._btn_copy.setText("Copy")


def show_client_info_dialog(parent, *, mpv_version: str = "") -> None:
    """Open the modal Client Information dialog and dispose it afterward."""
    dlg = ClientInfoDialog(parent, mpv_version=mpv_version)
    try:
        dlg.exec()
    finally:
        dlg.deleteLater()
