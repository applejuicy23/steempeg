"""Health badge and anchored popup shared by the desktop and Express players."""
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QLabel, QMenu, QWidget, QWidgetAction

from steempeg.core.dash.health import HEALTH_COLORS, ClipHealth
from steempeg.ui import design_tokens as tok, ui_theme as ut
from steempeg.ui.icon_assets import (
    health_icon,
    health_issue_critical_pixmap,
    health_issue_info_pixmap,
    health_issue_warning_pixmap,
    health_issue_wrench_pixmap,
)
from steempeg.ui.player_header_layout import player_header_chip_qfont


_CRITICAL_ISSUE_MARKERS = (
    "missing or corrupt",
    "no video chunks",
    "cannot read manifest",
    "cannot be opened",
    "unplayable",
    "no playable manifest",
    "empty or unreadable",
    "file missing",
)


def classify_health_issue(issue: str, *, report_level: ClipHealth | None = None) -> str:
    """Map a clip health issue string to its icon severity tier."""
    low = (issue or "").strip().lower()
    if "reconstructed manifest" in low:
        return "reconstructed"
    if (
        "no audio track" in low
        or low.startswith("scope:")
        or "no issues detected" in low
        or "looks consistent" in low
    ):
        return "info"
    if report_level == ClipHealth.DEAD or any(m in low for m in _CRITICAL_ISSUE_MARKERS):
        return "critical"
    return "warning"


def _issue_pixmap_for_kind(kind: str, *, size: int = 16, dpr: float | None = None):
    if kind == "reconstructed":
        return health_issue_wrench_pixmap(size, dpr=dpr)
    if kind == "info":
        return health_issue_info_pixmap(size, dpr=dpr)
    if kind == "critical":
        return health_issue_critical_pixmap(size, dpr=dpr)
    return health_issue_warning_pixmap(size, dpr=dpr)


def add_health_issue_row(
    menu: QMenu, issue_text: str, *, report_level: ClipHealth | None = None
) -> QWidgetAction:
    """Insert a non-clickable icon + padded-label row into a clip/rendered health menu."""
    kind = classify_health_issue(issue_text, report_level=report_level)
    row_host = QWidget(menu)
    row_host.setProperty("health_issue_kind", kind)
    row_host.setProperty("health_issue_text", issue_text)
    row = QHBoxLayout(row_host)
    row.setContentsMargins(12, 7, 16, 7)
    row.setSpacing(8)

    icon_lbl = QLabel(row_host)
    icon_lbl.setFixedSize(16, 16)
    icon_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
    icon_lbl.setStyleSheet("background: transparent; padding-bottom: 1px;")
    dpr = max(2.0, float(menu.devicePixelRatioF() or 1.0))
    icon_lbl.setPixmap(_issue_pixmap_for_kind(kind, size=16, dpr=dpr))

    text_lbl = QLabel(issue_text, row_host)
    text_lbl.setTextFormat(Qt.TextFormat.PlainText)
    text_lbl.setStyleSheet(
        f"color: #e6e6ea; font-weight: bold; font-size: 13px;"
        f" font-family: {tok.FONT_APP}; background: transparent;"
    )

    row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
    row.addWidget(text_lbl, 0, Qt.AlignmentFlag.AlignVCenter)
    row.addStretch(1)

    act = QWidgetAction(menu)
    act.setDefaultWidget(row_host)
    act.setEnabled(True)
    menu.addAction(act)
    return act


def apply_clip_health_button(
    button, report, *, pad="4px 12px 4px 10px", font_px=13, icon_px=18, min_h=30
) -> None:
    color = report.color
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    button.setToolTip(report.summary())
    button.setIcon(health_icon(report.level, icon_px))
    button.setIconSize(QSize(icon_px, icon_px))
    button.setText(f" {report.label}")
    button.setMinimumHeight(min_h)
    button.setMinimumWidth(0)
    button.setMaximumWidth(16777215)
    button.setFont(player_header_chip_qfont(font_px))
    button.setStyleSheet(
        f"QPushButton {{"
        f"background-color: rgba({r}, {g}, {b}, 0.22);"
        f"color: {color};"
        f"border: 2px solid {color};"
        f"border-radius: 8px;"
        f"font-weight: bold;"
        f"font-size: {font_px}px;"
        f"padding: {pad};"
        f"font-family: {tok.FONT_APP};"
        f"}}"
        f"QPushButton:hover {{ background-color: rgba({r}, {g}, {b}, 0.35); }}"
    )
    button.show()


def apply_clip_health_verifying_button(
    button, *, pad="4px 12px 4px 10px", font_px=13, icon_px=18, min_h=30
) -> None:
    """Style the player health chip while salvage playback verification is active."""
    color = HEALTH_COLORS.get(ClipHealth.CURED, "#9b7fd4")
    r, g, b = int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)
    button.setToolTip("Verifying salvage playback before marking this clip Cured…")
    button.setIcon(health_icon(ClipHealth.CURED, icon_px))
    button.setIconSize(QSize(icon_px, icon_px))
    button.setText(" Verification…")
    button.setMinimumHeight(min_h)
    button.setMinimumWidth(0)
    button.setMaximumWidth(16777215)
    button.setFont(player_header_chip_qfont(font_px))
    button.setStyleSheet(
        f"QPushButton {{"
        f"background-color: rgba({r}, {g}, {b}, 0.22);"
        f"color: {color};"
        f"border: 2px solid {color};"
        f"border-radius: 8px;"
        f"font-weight: bold;"
        f"font-size: {font_px}px;"
        f"padding: {pad};"
        f"font-family: {tok.FONT_APP};"
        f"}}"
        f"QPushButton:hover {{ background-color: rgba({r}, {g}, {b}, 0.35); }}"
    )
    button.show()


def build_clip_health_menu(parent, display) -> QMenu:
    menu = QMenu(parent)
    menu.setStyleSheet(ut.health_menu_stylesheet())

    # Title row as a widget: icon sits next to the label (not a reserved muted
    # left column), and keeps full color even though the row is non-clickable.
    title_host = QWidget(menu)
    title_row = QHBoxLayout(title_host)
    title_row.setContentsMargins(12, 8, 16, 8)
    title_row.setSpacing(8)
    title_icon = QLabel()
    title_icon.setPixmap(health_icon(display.level, 16).pixmap(16, 16))
    title_icon.setFixedSize(16, 16)
    title_lbl = QLabel(display.label)
    title_lbl.setStyleSheet(
        f"color: {display.color}; font-weight: bold; font-size: 13px;"
        f" font-family: {tok.FONT_APP}; background: transparent;"
    )
    title_row.addWidget(title_icon, 0, Qt.AlignVCenter)
    title_row.addWidget(title_lbl, 0, Qt.AlignVCenter)
    title_row.addStretch(1)
    title_act = QWidgetAction(menu)
    title_act.setDefaultWidget(title_host)
    # Keep enabled so Qt doesn't desaturate the row into greyscale.
    # No trigger is connected, so it still behaves like a visual header.
    title_act.setEnabled(True)
    menu.addAction(title_act)
    menu.addSeparator()

    if display.issues:
        for issue in display.issues:
            add_health_issue_row(menu, issue, report_level=display.level)
    else:
        act = menu.addAction("No issues detected.")
        act.setEnabled(False)

    return menu
