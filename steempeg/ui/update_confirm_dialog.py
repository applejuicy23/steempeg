"""Steempeg-styled confirmation before starting an update."""
from __future__ import annotations

from enum import Enum

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QVBoxLayout

from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.icon_assets import arrow_pixmap, title_bar_update_pixmap, tinted_pixmap
from steempeg.ui.release_communication import release_button
from steempeg.ui.ui_density import scaled_dialog_size
from steempeg.ui.widgets.dialog_chrome import SteempegDialog
from steempeg.version import APP_VERSION_STR


class UpdateConfirmChoice(Enum):
    CANCEL = "cancel"
    UPDATE = "update"
    UPDATE_KEEP_BACKUP = "update_keep_backup"


class UpdateConfirmDialog(SteempegDialog):
    def __init__(
        self,
        target_version: str,
        parent=None,
        *,
        bar_color: str | None = None,
        bg_color: str | None = None,
    ):
        super().__init__("Before updating", parent, bar_color=bar_color, bg_color=bg_color)
        self._choice = UpdateConfirmChoice.CANCEL
        self.content_layout.setSpacing(10)
        self._add_install_card(target_version.lstrip("vV"))
        self._add_backup_card()
        self.content_layout.addStretch()
        actions = QHBoxLayout()
        actions.setSpacing(8)
        cancel = release_button(actions, "Cancel", self._on_cancel)
        ut.set_stylesheet_if_changed(cancel, ut.about_danger_button_stylesheet())
        actions.addStretch()
        release_button(actions, "Update", self._on_update)
        primary = release_button(actions, "Update && keep backup", self._on_update_backup, primary=True)
        primary.setDefault(True)
        self.content_layout.addLayout(actions)

        self.ensurePolished()
        layout = self.layout()
        width, _ = scaled_dialog_size(540, 318, parent=parent)
        width = max(width, layout.minimumSize().width())
        height = layout.totalHeightForWidth(width)
        self.setFixedSize(width, max(height, layout.minimumSize().height()))

    def _add_install_card(self, target_version: str) -> None:
        card = self._panel("UpdateInstallCard")
        body = QVBoxLayout(card)
        body.setContentsMargins(14, 12, 14, 12)
        body.setSpacing(10)

        heading = QHBoxLayout()
        heading.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(title_bar_update_pixmap(tok.TEXT_TITLE, 18))
        heading.addWidget(icon, 0, Qt.AlignmentFlag.AlignVCenter)
        title = QLabel("Install Steempeg")
        title.setStyleSheet(tok.STYLE_PANEL_HEADING)
        heading.addWidget(title, 1)
        body.addLayout(heading)

        versions = QHBoxLayout()
        versions.setSpacing(10)
        palette = ut.active_palette()
        for caption, version, target in (
            ("Installed", APP_VERSION_STR, False),
            ("Selected", target_version, True),
        ):
            tile = QFrame()
            tile.setObjectName("UpdateVersionTile")
            fill = "rgba(178, 154, 231, 0.10)" if target else palette.bg_elevated
            border = "#b29ae7" if target else palette.border_panel
            ut.set_stylesheet_if_changed(
                tile, f"QFrame#UpdateVersionTile {{ background-color: {fill};"
                      f" border: 1px solid {border}; border-radius: 8px; }}",
            )
            tile_layout = QVBoxLayout(tile)
            tile_layout.setContentsMargins(10, 6, 10, 7)
            tile_layout.setSpacing(2)
            tile_layout.addWidget(self._caption(caption, muted=True))
            value = QLabel(f"v{version}")
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setWordWrap(True)
            value.setStyleSheet(tok.STYLE_PANEL_HEADING)
            tile_layout.addWidget(value)
            versions.addWidget(tile, 1)
            if not target:
                arrow = QLabel()
                arrow.setPixmap(arrow_pixmap(12, direction="right"))
                versions.addWidget(arrow, 0, Qt.AlignmentFlag.AlignVCenter)
        body.addLayout(versions)
        body.addWidget(self._caption("Steempeg closes while the updater installs the selected version."))

    def _add_backup_card(self) -> None:
        card = self._panel("UpdateBackupCard")
        row = QHBoxLayout(card)
        row.setContentsMargins(14, 12, 14, 12)
        row.setSpacing(10)
        icon = QLabel()
        icon.setPixmap(tinted_pixmap("history.png", tok.TEXT_TITLE, 18))
        row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
        body = QVBoxLayout()
        body.setSpacing(4)
        heading = QLabel("Keep a backup")
        heading.setStyleSheet(tok.STYLE_PANEL_HEADING)
        body.addWidget(heading)
        body.addWidget(self._caption("Save this build so you can restore it from Update Center."))
        body.addWidget(self._caption("Restore is available for v37 and later.", muted=True))
        row.addLayout(body, 1)

    def _panel(self, name: str) -> QFrame:
        panel = QFrame()
        panel.setObjectName(name)
        palette = ut.active_palette()
        ut.set_stylesheet_if_changed(
            panel, f"QFrame#{name} {{ background-color: {palette.bg_shell};"
                   f" border: 1px solid {palette.border_card}; border-radius: 12px; }}",
        )
        self.content_layout.addWidget(panel)
        return panel

    @staticmethod
    def _caption(text: str, *, muted: bool = False) -> QLabel:
        label = QLabel(text)
        label.setWordWrap(True)
        label.setStyleSheet(tok.STYLE_PANEL_SUBTITLE + (f"color: {tok.TEXT_MUTED};" if muted else ""))
        return label

    @property
    def choice(self) -> UpdateConfirmChoice:
        return self._choice

    def _on_cancel(self) -> None:
        self._choice = UpdateConfirmChoice.CANCEL
        self.reject()

    def _on_update(self) -> None:
        self._choice = UpdateConfirmChoice.UPDATE
        self.accept()

    def _on_update_backup(self) -> None:
        self._choice = UpdateConfirmChoice.UPDATE_KEEP_BACKUP
        self.accept()
