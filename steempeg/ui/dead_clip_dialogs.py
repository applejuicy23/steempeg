"""Steempeg-styled dialogs for dead-clip salvage and investigation verdict flows."""
from __future__ import annotations

from enum import Enum

from PySide6.QtCore import QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from steempeg.infra.paths import get_resource_path
from steempeg.ui.pro_appearance import set_accent_stylesheet
from steempeg.ui.widgets.steempeg_check import SteempegCheckBox


class _YesNoChoice(Enum):
    NO = "no"
    YES = "yes"


_CARD_W = 640
_CARD_MASCOT_SIZE = 136
_CARD_MASCOT_SLOT_W = 140
_CARD_BUTTON_GAP = 24
_VERDICT_W = 740
_VERDICT_H = 430
_VERDICT_MASCOT_SIZE = 152
_VERDICT_MASCOT_SLOT_W = 156


def _build_mascot_pixmap(
    asset_name: str,
    max_px: int,
    *,
    rounded: bool = False,
    dpr: float = 2.0,
) -> QPixmap:
    """Scale a mascot PNG cleanly at HiDPI with optional rounded-card clipping."""
    scale = max(2.0, float(dpr or 1.0))
    target_px = max(1, int(round(max_px * scale)))
    raw = QPixmap(get_resource_path(asset_name))
    if raw.isNull():
        return QPixmap()

    scaled = raw.scaled(
        target_px,
        target_px,
        Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
    if scaled.isNull():
        return QPixmap()

    if not rounded:
        scaled.setDevicePixelRatio(scale)
        return scaled

    w, h = scaled.width(), scaled.height()
    out = QPixmap(w, h)
    out.fill(Qt.GlobalColor.transparent)
    radius = 14.0 * scale

    painter = QPainter(out)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

    clip_rect = QRectF(0.5, 0.5, max(1.0, w - 1.0), max(1.0, h - 1.0))
    clip_path = QPainterPath()
    clip_path.addRoundedRect(clip_rect, radius, radius)
    painter.setClipPath(clip_path)
    painter.drawPixmap(0, 0, scaled)

    painter.setClipping(False)
    pen = QPen(QColor(255, 255, 255, 28))
    pen.setWidthF(max(1.0, 1.0 * scale * 0.5))
    painter.setPen(pen)
    painter.drawRoundedRect(clip_rect, radius, radius)
    painter.end()

    out.setDevicePixelRatio(scale)
    return out


def _mascot_label(
    asset_name: str,
    max_px: int,
    slot_w: int,
    *,
    rounded: bool = False,
    dpr: float = 2.0,
    parent: QWidget | None = None,
) -> QWidget:
    """Wrap a mascot pixmap in a top-aligned fixed-width slot matching the title."""
    host = QWidget(parent)
    host.setFixedWidth(slot_w)
    host.setStyleSheet("background: transparent; border: none;")
    lay = QVBoxLayout(host)
    lay.setContentsMargins(0, 4, 0, 0)
    lay.setSpacing(0)

    pic = QLabel(host)
    pic.setStyleSheet("background: transparent; border: none;")
    pic.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
    pix = _build_mascot_pixmap(asset_name, max_px, rounded=rounded, dpr=dpr)
    if not pix.isNull():
        pic.setPixmap(pix)
    lay.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignHCenter)
    lay.addStretch(1)
    return host


def _title_object_name(title_tone: str) -> str:
    if title_tone == "error":
        return "ErrorTitle"
    if title_tone == "success":
        return "SuccessTitle"
    return "AccentTitle"


class _CardDialog(QDialog):
    """Frameless card in the Render Failed dialog language with PRO accent support."""

    def __init__(
        self,
        mascot_asset: str,
        title: str,
        body: str,
        *,
        hints: list[str] | None = None,
        primary_label: str | None = None,
        secondary_label: str = "OK",
        title_tone: str = "accent",
        rich_body: bool = False,
        rounded_mascot: bool = False,
        object_name: str = "SteempegDeadClipCardDialog",
        window_title: str = "",
        parent=None,
    ):
        super().__init__(parent)
        from steempeg.ui import ui_theme as ut

        self._choice = _YesNoChoice.NO
        self.setObjectName(object_name)
        if window_title:
            self.setWindowTitle(window_title)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedWidth(_CARD_W)

        shell = QWidget(self)
        shell.setObjectName("RenderErrorShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        set_accent_stylesheet(shell, ut.render_error_dialog_stylesheet())
        self._shell = shell

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(shell)

        main_layout = QHBoxLayout(shell)
        main_layout.setContentsMargins(24, 22, 24, 22)
        main_layout.setSpacing(24)

        dpr = float(self.devicePixelRatioF() or 1.0)
        mascot_slot = _mascot_label(
            mascot_asset,
            _CARD_MASCOT_SIZE,
            _CARD_MASCOT_SLOT_W,
            rounded=rounded_mascot,
            dpr=dpr,
            parent=shell,
        )
        main_layout.addWidget(mascot_slot, 0, Qt.AlignmentFlag.AlignTop)

        col = QVBoxLayout()
        col.setSpacing(12)

        title_lbl = QLabel(title)
        title_lbl.setObjectName(_title_object_name(title_tone))
        title_lbl.setWordWrap(True)
        col.addWidget(title_lbl)

        if hints:
            from steempeg.core.dash.health import ClipHealth
            from steempeg.ui.player.clip_health_chrome import (
                _issue_pixmap_for_kind,
                classify_health_issue,
            )

            report_level = ClipHealth.DEAD if title_tone == "error" else None
            hints_col = QVBoxLayout()
            hints_col.setContentsMargins(0, 0, 0, 0)
            hints_col.setSpacing(6)
            for h in hints[:6]:
                kind = classify_health_issue(h, report_level=report_level)
                hint_row = QHBoxLayout()
                hint_row.setContentsMargins(0, 0, 0, 0)
                hint_row.setSpacing(8)

                text_lbl = QLabel(h, shell)
                text_lbl.setObjectName("ErrorHint")
                text_lbl.setWordWrap(True)
                text_lbl.setTextFormat(Qt.TextFormat.PlainText)
                text_lbl.ensurePolished()

                icon_lbl = QLabel(shell)
                icon_lbl.setFixedSize(16, max(16, text_lbl.fontMetrics().height()))
                icon_lbl.setAlignment(
                    Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
                )
                icon_lbl.setStyleSheet("background: transparent;")
                icon_lbl.setProperty("health_issue_kind", kind)
                icon_lbl.setPixmap(
                    _issue_pixmap_for_kind(kind, size=16, dpr=max(2.0, dpr))
                )

                hint_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignTop)
                hint_row.addWidget(text_lbl, 1, Qt.AlignmentFlag.AlignTop)
                hints_col.addLayout(hint_row)
            col.addLayout(hints_col)

        desc = QLabel(body)
        desc.setObjectName("ErrorDesc")
        desc.setWordWrap(True)
        if rich_body:
            desc.setTextFormat(Qt.TextFormat.RichText)
        col.addWidget(desc)
        col.addSpacing(_CARD_BUTTON_GAP)
        col.addStretch(1)

        # Optional row above the buttons (e.g. a checkbox) — subclasses fill it.
        self.extra_layout = QVBoxLayout()
        self.extra_layout.setSpacing(6)
        col.addLayout(self.extra_layout)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)

        btn_secondary = QPushButton(secondary_label)
        btn_secondary.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_secondary.clicked.connect(lambda: self._finish(_YesNoChoice.NO))
        actions.addWidget(btn_secondary)

        if primary_label:
            btn_primary = QPushButton(primary_label)
            btn_primary.setObjectName("AccentBtn")
            btn_primary.setCursor(Qt.CursorShape.PointingHandCursor)
            btn_primary.clicked.connect(lambda: self._finish(_YesNoChoice.YES))
            actions.addWidget(btn_primary)

        col.addLayout(actions)
        main_layout.addLayout(col, 1)
        self._main_layout = main_layout
        self._live_scale_keep_centered = True
        self._centered_once = False
        self._fit_height()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._centered_once:
            from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

            self._centered_once = True
            self.adjustSize()
            center_dialog_on_host(self)

    def _fit_height(self) -> None:
        """Lock height to the wrapped content (call again after adding extras)."""
        lay = self._main_layout
        lay.activate()
        h = lay.totalHeightForWidth(_CARD_W) if lay.hasHeightForWidth() else -1
        if h <= 0:
            h = lay.totalSizeHint().height()
        self.setFixedHeight(max(h, lay.totalMinimumSize().height()))

    def apply_ui_theme_chrome(self) -> None:
        """Live-retint if Settings switches theme or PRO accent while open."""
        from steempeg.ui import ui_theme as ut

        set_accent_stylesheet(self._shell, ut.render_error_dialog_stylesheet())

    def _finish(self, choice: _YesNoChoice) -> None:
        self._choice = choice
        if choice == _YesNoChoice.YES:
            self.accept()
        else:
            self.reject()

    @property
    def accepted_yes(self) -> bool:
        return self._choice == _YesNoChoice.YES


class DeadClipOfferDialog(_CardDialog):
    """First time a dead clip is opened — offer salvage."""

    def __init__(self, issues: list[str], parent=None, **_theme):
        super().__init__(
            "dororo_chupi.png",
            "This clip is marked Dead and won't play normally",
            "Steempeg can try to salvage it from surviving chunks. "
            "If the decoder header is missing, recovery uses a healthy same-game "
            "clip from your library, or a bundled donor for that game when available. "
            "No donor at all = usually unrecoverable.",
            hints=issues,
            primary_label="Try to recover",
            secondary_label="Not now",
            title_tone="error",
            object_name="SteempegDeadClipOfferDialog",
            window_title="Dead Clip",
            parent=parent,
        )


class DeadClipSalvageDialog(_CardDialog):
    """Force play (salvage) — explicit user gamble."""

    def __init__(self, parent=None, **_theme):
        super().__init__(
            "itsfine_chupi.png",
            "Try to force-play this dead clip?",
            "Steempeg can rebuild a salvage manifest from surviving chunks. "
            "If this clip's own decoder header (init) is missing or corrupt, "
            "recovery borrows one from a healthy same-game library clip, "
            "or from Steempeg's bundled donor pack for that game when present. "
            "Without any same-game donor, salvage usually cannot work.\n\n"
            "You may see garbled video, only audio, or nothing. "
            "After 5 seconds of playback, Steempeg will ask if the clip worked.",
            primary_label="Try anyway",
            secondary_label="Cancel",
            rounded_mascot=True,
            object_name="SteempegDeadClipSalvageDialog",
            window_title="Force play (salvage)",
            parent=parent,
        )


class DeadClipSalvageFailedDialog(_CardDialog):
    """Salvage manifest could not be built."""

    def __init__(self, parent=None, **_theme):
        super().__init__(
            "chupi_error.png",
            "Could not recover this clip",
            "Either there are no usable video chunks, or the decoder header is gone "
            "and no same-game donor was found (library or bundled pack).\n\n"
            "Add at least one working clip of this game — or wait for a bundled donor "
            "for this title — then try Force play (salvage) again.",
            secondary_label="OK",
            title_tone="error",
            object_name="SteempegDeadClipSalvageFailedDialog",
            window_title="Nothing to salvage",
            parent=parent,
        )


class DeadClipSalvageVerifyDialog(_CardDialog):
    """After salvage playback runs — ask the user to confirm recovery."""

    def __init__(self, parent=None, **_theme):
        super().__init__(
            "investigation_phoebechupi.png",
            "Did the salvaged clip play correctly?",
            "If playback looks or sounds right, Steempeg will run an internal check. "
            "Only when real decoded playback is detected will this clip be marked "
            "<b>Cured</b> and allowed into the render queue.<br><br>"
            "Saying yes without actual playback will not grant Cured status.",
            primary_label="Yes, it works",
            secondary_label="Not yet",
            rich_body=True,
            object_name="SteempegDeadClipSalvageVerifyDialog",
            window_title="Salvage playback",
            parent=parent,
        )
        self._chk_auto_play = SteempegCheckBox(
            "Always play this clip via salvage without asking",
        )
        self.extra_layout.addWidget(self._chk_auto_play)
        self._fit_height()

    def always_play_salvage(self) -> bool:
        return self._chk_auto_play.isChecked()


class DeadClipVerdictDialog(QDialog):
    """Render-Failed-style investigation verdict window with collapsible log."""

    def __init__(
        self,
        *,
        verified: bool,
        summary: str = "",
        report_log: str = "",
        parent=None,
        **_theme,
    ):
        super().__init__(parent)
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.widgets.vertical_scrollbar import (
            ensure_steempg_vertical_scrollbar,
            error_dialog_scrollbar_chrome,
        )

        self._verified = bool(verified)
        self._report_log = (report_log or "").strip() or (
            "No investigation details were recorded."
        )
        self.setObjectName("SteempegDeadClipVerdictDialog")
        self.setWindowTitle(
            "Investigation Verdict — Clip Cured"
            if self._verified
            else "Investigation Verdict — Not Verified"
        )
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(_VERDICT_W, _VERDICT_H)

        shell = QWidget(self)
        shell.setObjectName("RenderErrorShell")
        shell.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        set_accent_stylesheet(shell, ut.render_error_dialog_stylesheet())
        self._shell = shell

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.addWidget(shell)

        main_layout = QHBoxLayout(shell)
        main_layout.setContentsMargins(24, 22, 24, 22)
        main_layout.setSpacing(24)

        dpr = float(self.devicePixelRatioF() or 1.0)
        mascot_asset = "chupi_success.png" if self._verified else "chupi_error.png"
        mascot_slot = _mascot_label(
            mascot_asset,
            _VERDICT_MASCOT_SIZE,
            _VERDICT_MASCOT_SLOT_W,
            dpr=dpr,
        )
        main_layout.addWidget(mascot_slot, 0, Qt.AlignmentFlag.AlignTop)

        content = QVBoxLayout()
        content.setSpacing(12)

        header = QVBoxLayout()
        header.setSpacing(4)
        title_lbl = QLabel(
            "Investigation Verdict: Clip Cured"
            if self._verified
            else "Investigation Verdict: Playback Not Verified"
        )
        title_lbl.setObjectName("SuccessTitle" if self._verified else "ErrorTitle")
        title_lbl.setWordWrap(True)
        header.addWidget(title_lbl)

        default_summary = (
            "Playback verified — this clip is now marked Cured and unlocked for rendering."
            if self._verified
            else "Internal verification could not confirm working playback — "
            "clip stays marked Dead."
        )
        summary_lbl = QLabel((summary or "").strip() or default_summary)
        summary_lbl.setObjectName("ErrorHint")
        summary_lbl.setWordWrap(True)
        header.addWidget(summary_lbl)
        content.addLayout(header)

        log_toggle = QPushButton("Hide investigation log")
        log_toggle.setObjectName("ErrorLogToggle")
        log_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        log_toggle.setFlat(True)
        self._log_toggle = log_toggle
        self._log_visible = True

        text_edit = QTextEdit()
        text_edit.setReadOnly(True)
        if self._verified:
            text_edit.setObjectName("VerdictLogSuccess")
        text_edit.setPlainText(self._report_log)
        ensure_steempg_vertical_scrollbar(
            text_edit, chrome=error_dialog_scrollbar_chrome()
        )
        self._log_edit = text_edit

        log_host = QWidget(shell)
        log_host.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        log_host_lay = QVBoxLayout(log_host)
        log_host_lay.setContentsMargins(0, 0, 0, 0)
        log_host_lay.setSpacing(0)
        log_host_lay.addWidget(text_edit)

        log_toggle.clicked.connect(self._toggle_log)
        content.addWidget(log_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        content.addWidget(log_host, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        actions.addStretch(1)

        btn_copy = QPushButton("Copy Log")
        btn_copy.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_copy.clicked.connect(self._copy_log)
        self._btn_copy = btn_copy
        actions.addWidget(btn_copy)

        btn_ok = QPushButton("OK")
        btn_ok.setObjectName("AccentBtn")
        btn_ok.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_ok.clicked.connect(self.accept)
        actions.addWidget(btn_ok)

        content.addLayout(actions)
        main_layout.addLayout(content, 1)

        self._live_scale_keep_centered = True
        self._centered_once = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if not self._centered_once:
            from steempeg.ui.widgets.dialog_chrome import center_dialog_on_host

            self._centered_once = True
            center_dialog_on_host(self)

    def _toggle_log(self) -> None:
        self._log_visible = not self._log_visible
        self._log_edit.setVisible(self._log_visible)
        self._log_toggle.setText(
            "Hide investigation log" if self._log_visible else "Show investigation log"
        )

    def _copy_log(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self._report_log)
        self._btn_copy.setText("Copied!")
        QTimer.singleShot(1500, self._restore_copy_label)

    def _restore_copy_label(self) -> None:
        try:
            self._btn_copy.setText("Copy Log")
        except RuntimeError:
            pass

    def apply_ui_theme_chrome(self) -> None:
        """Live-retint if Settings switches theme or PRO accent while open."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.widgets.vertical_scrollbar import (
            ensure_steempg_vertical_scrollbar,
            error_dialog_scrollbar_chrome,
        )

        set_accent_stylesheet(self._shell, ut.render_error_dialog_stylesheet())
        ensure_steempg_vertical_scrollbar(
            self._log_edit, chrome=error_dialog_scrollbar_chrome()
        )


def show_salvage_verdict_dialog(
    parent,
    *,
    verified: bool,
    summary: str = "",
    report_log: str = "",
) -> None:
    """Show the Investigation Verdict window for a salvage check."""
    dlg = DeadClipVerdictDialog(
        verified=verified,
        summary=summary,
        report_log=report_log,
        parent=parent,
    )
    try:
        dlg.exec()
    finally:
        dlg.deleteLater()


def show_clip_cured_dialog(parent, report_log: str = "") -> None:
    """Show the Cured investigation verdict dialog."""
    show_salvage_verdict_dialog(
        parent,
        verified=True,
        report_log=report_log
        or "VERDICT: PASS — Salvage playback verified and clip marked Cured.",
    )


def run_salvage_demo(
    parent, host=None, *, salvage_fails: bool = False, verify_fails: bool = False
) -> str:
    """Walk the real Dead Clip → salvage → verify → Verdict dialogs with no clip I/O.

    Returns a short outcome tag for the caller's log.
    """
    theme = dialog_theme(host) if host is not None else {}
    offer = DeadClipOfferDialog(
        [
            "Missing or corrupt video init segment (init-stream0.m4s)",
            "Demo issue — no real clip is touched",
        ],
        parent=parent,
        **theme,
    )
    if not (offer.exec() and offer.accepted_yes):
        return "offer declined"

    confirm = DeadClipSalvageDialog(parent=parent, **theme)
    if not (confirm.exec() and confirm.accepted_yes):
        return "salvage cancelled"

    if salvage_fails:
        DeadClipSalvageFailedDialog(parent=parent, **theme).exec()
        return "salvage failed"

    verify = DeadClipSalvageVerifyDialog(parent=parent, **theme)
    if not (verify.exec() and verify.accepted_yes):
        return "verify skipped"

    if verify_fails:
        demo_log = (
            "Clip: demo_dead_clip_folder\n"
            "Initial issues: Missing or corrupt video init segment (init-stream0.m4s)\n"
            "Manifest: session_salvage.mpd\n"
            "Init source: borrowed library donor (demo_healthy_clip)\n"
            "Video chunks: 14\n"
            "Observation window: 5.00s (samples: 6)\n"
            "Active media match: True\n"
            "idle_active: True | eof_reached: False\n"
            "Decoded resolution: none | had_frame: False\n"
            "max_time_pos: 0.00s | live time_pos: 0.00s | duration: 0.00s\n"
            "VERDICT: FAIL — No decoded playback was detected."
        )
        show_salvage_verdict_dialog(
            parent,
            verified=False,
            summary="Internal verification could not confirm playback: No decoded playback was detected.",
            report_log=demo_log,
        )
        return "verify failed"

    demo_log = (
        "Clip: demo_dead_clip_folder\n"
        "Initial issues: Video chunks present but no playable manifest\n"
        "Manifest: session_salvage.mpd\n"
        "Init source: own init-stream0.m4s\n"
        "Video chunks: 24\n"
        "Observation window: 5.04s (samples: 18)\n"
        "Active media match: True\n"
        "idle_active: False | eof_reached: False\n"
        "Decoded resolution: 2560x1440 | had_frame: True\n"
        "max_time_pos: 4.92s | live time_pos: 4.92s | duration: 48.10s\n"
        "VERDICT: PASS — Real decoded playback confirmed; clip marked Cured."
    )
    show_clip_cured_dialog(parent, report_log=demo_log)
    return "cured"


def dialog_theme(parent) -> dict:
    from steempeg.ui import design_tokens as tok

    theme = tok.chrome_theme_colors(getattr(parent, "_chrome_theme", tok.DEFAULT_CHROME_THEME))
    return {"bar_color": theme["title_bar"], "bg_color": theme["app_bg"]}
