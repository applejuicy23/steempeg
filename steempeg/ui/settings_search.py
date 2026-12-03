"""Search and navigation for the live Settings form."""
from __future__ import annotations

import re
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPoint, Qt, Signal
from PySide6.QtGui import QTextDocumentFragment
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QPushButton, QSpinBox, QVBoxLayout, QWidget,
)

from steempeg.ui import design_tokens as tok, ui_theme as ut
from steempeg.ui.icon_assets import loupe_icon
from steempeg.ui.library.library_styles import (
    LIBRARY_SCROLLBAR_VERTICAL, install_library_vertical_scrollbar,
)
from steempeg.ui.settings_layouts import SECTION_TITLE_PROPERTY, settings_page_title_stylesheet
from steempeg.ui.widgets.setting_help import SettingHelpButton


_FIELD_TYPES = (QCheckBox, QComboBox, QLineEdit, QPushButton, QSpinBox)
_WORDS = re.compile(r"[^\W_]+")
_ICON_SIZE = 16
_ICON_GAP = 10
_FIELD_BORDER = 2
_QUICK_MATCHES = 4
_RESULT_PADDING = 4


@dataclass(frozen=True)
class _SearchEntry:
    name: str
    target: QWidget


@dataclass(frozen=True)
class _SearchCard:
    widget: QWidget
    page_index: int
    source: QVBoxLayout
    index: int
    section: str
    fields: tuple[_SearchEntry, ...]
    labels: tuple[QLabel, ...]


def _settings_fields(layout):
    """Associate each live control with its displayed name."""
    label = ""
    for index in range(layout.count()):
        item = layout.itemAt(index)
        widget = item.widget()
        if isinstance(widget, SettingHelpButton):
            continue
        if isinstance(widget, QLabel):
            if widget.property(SECTION_TITLE_PROPERTY):
                label = ""
            elif widget.textFormat() != Qt.TextFormat.RichText:
                label = widget.text()
            continue
        if isinstance(widget, _FIELD_TYPES):
            if isinstance(widget, (QCheckBox, QPushButton)):
                name = widget.accessibleName() or widget.text()
            else:
                name = widget.accessibleName() or label
                label = ""
            if name.strip():
                yield _SearchEntry(name.strip(), widget)
        else:
            child = item.layout() if widget is None else widget.layout()
            if child is not None:
                yield from _settings_fields(child)
            label = ""


def _matches(terms, text):
    words = _WORDS.findall(text.casefold())
    return all(any(term in word for word in words) for term in terms)


class SettingsSearch(QWidget):
    """Offer quick matches in the rail and show grouped results in the body."""

    setting_selected = Signal(QWidget)
    results_visible = Signal(bool)

    def __init__(self, parent, page_visible):
        super().__init__(parent)
        self._cards: list[_SearchCard] = []
        self._shown_cards: tuple[_SearchCard, ...] = ()
        self._groups: list[tuple[QWidget, QVBoxLayout, QLabel]] = []
        self._suggestions: list[QWidget] = []
        self._page_visible = page_visible

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self._edit = QLineEdit()
        self._edit.setObjectName("settingsSearchInput")
        self._edit.setPlaceholderText("Search...")
        self._edit.setAccessibleName("Search settings")
        self._edit.setClearButtonEnabled(True)
        self._edit.installEventFilter(self)
        icon_layout = QHBoxLayout(self._edit)
        icon_layout.setContentsMargins(_FIELD_BORDER + _ICON_GAP, 0, 0, 0)
        self._icon = QLabel()
        self._icon.setFixedSize(_ICON_SIZE, _ICON_SIZE)
        self._icon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        icon_layout.addWidget(self._icon, 0, Qt.AlignmentFlag.AlignVCenter)
        icon_layout.addStretch(1)
        layout.addWidget(self._edit)

        self.results_body = QWidget()
        self.results_body.setAccessibleName("Settings search results")
        self._result_layout = QVBoxLayout(self.results_body)
        self._result_layout.setContentsMargins(12, 12, 12, 12)
        self._result_layout.setSpacing(14)
        self._empty = QLabel("No matching settings")
        self._empty.hide()
        self._result_layout.addWidget(self._empty)
        self._result_layout.addStretch(1)
        # A child overlay stays inside the dialog and leaves the rail in place.
        self._quick = self._make_results("Suggested settings", parent)
        self._edit.textChanged.connect(self._update_results)
        QApplication.instance().focusChanged.connect(self._sync_quick_visibility)

    def _make_results(self, name, parent=None):
        results = QListWidget(parent)
        results.setObjectName("settingsSearchResults")
        results.setAccessibleName(name)
        results.setMouseTracking(True)
        results.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        results.itemClicked.connect(self._activate)
        results.itemActivated.connect(self._activate)
        results.installEventFilter(self)
        results.hide()
        install_library_vertical_scrollbar(results)
        return results

    def index_page(self, page_index, title, layout):
        group = QWidget()
        group_layout = QVBoxLayout(group)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(layout.spacing())
        heading = QLabel(title)
        group_layout.addWidget(heading)
        group.hide()
        self._result_layout.insertWidget(self._result_layout.count() - 1, group)
        self._groups.append((group, group_layout, heading))

        for index in range(layout.count()):
            widget = layout.itemAt(index).widget()
            if widget is None or widget.layout() is None:
                continue
            labels = tuple(widget.findChildren(QLabel))
            section = next((label.text() for label in labels if label.property(SECTION_TITLE_PROPERTY)), "")
            fields = tuple(_settings_fields(widget.layout()))
            self._cards.append(_SearchCard(widget, page_index, layout, index, section, fields, labels))

    def clear(self):
        self._edit.clear()

    def refresh(self):
        if self._edit.text().strip():
            self._update_results(self._edit.text())

    def apply_chrome(self):
        palette = ut.active_palette()
        padding = _ICON_SIZE + 2 * _ICON_GAP
        self._edit.setStyleSheet(
            ut.settings_dialog_line_edit_stylesheet()
            + f"QLineEdit#settingsSearchInput {{ padding-left: {padding}px; border-radius: 17px; }}"
        )
        self._icon.setPixmap(loupe_icon(_ICON_SIZE, color=tok.TEXT_MUTED).pixmap(_ICON_SIZE))
        style = f"""
            QListWidget#settingsSearchResults {{
                background: {palette.bg_settings_panel}; color: {tok.TEXT_PRIMARY};
                border: 1px solid {palette.border_card}; border-radius: 8px;
                padding: {_RESULT_PADDING}px; outline: none;
            }}
            QListWidget#settingsSearchResults::item {{
                border: 1px solid transparent; border-radius: 5px; padding: 5px 8px;
            }}
            QListWidget#settingsSearchResults::item:hover {{
                background: {palette.neo_nav_hover_bg};
            }}
            QListWidget#settingsSearchResults::item:selected {{
                background: {palette.neo_nav_checked_bg}; color: {tok.TEXT_TITLE};
                border-color: {palette.neo_nav_checked_border};
            }}
        """ + LIBRARY_SCROLLBAR_VERTICAL
        self._quick.setStyleSheet(style)
        for _, _, heading in self._groups:
            heading.setStyleSheet(settings_page_title_stylesheet())
        self._empty.setStyleSheet(f"color: {tok.TEXT_MUTED}; background: transparent;")
        self._sync_quick_visibility()

    def _update_results(self, text):
        self._quick.clear()
        self._suggestions.clear()
        query = text.strip().casefold()
        if not query:
            self._show_cards(())
            self._quick.hide()
            self.results_visible.emit(False)
            return

        terms = _WORDS.findall(query)
        matching_cards = []
        suggestions = []
        if terms:
            for card in self._cards:
                if card.widget.isHidden() or not self._page_visible(card.page_index):
                    continue
                entries = self._card_matches(card, terms)
                if entries:
                    matching_cards.append(card)
                    for entry in entries:
                        name = entry.name.casefold()
                        rank = (name != query, not _matches(terms, name))
                        suggestions.append((rank, card, entry))
        self._show_cards(tuple(matching_cards))
        self._empty.setVisible(not matching_cards)
        self.results_visible.emit(True)

        for _, card, entry in sorted(suggestions, key=lambda match: match[0])[:_QUICK_MATCHES]:
            item = QListWidgetItem(entry.name)
            item.setData(Qt.ItemDataRole.UserRole, len(self._suggestions))
            title = self._groups[card.page_index][2].text()
            item.setToolTip(" › ".join(part for part in (title, card.section, entry.name) if part))
            self._suggestions.append(entry.target)
            self._quick.addItem(item)
        self._quick.setCurrentRow(0)
        self._sync_quick_visibility()

    @staticmethod
    def _card_matches(card, terms):
        fields = [
            field for field in card.fields
            if field.target.isVisibleTo(card.widget)
            and _matches(terms, f"{field.name} {card.section}")
        ]
        if fields:
            return fields
        for label in card.labels:
            if not label.isVisibleTo(card.widget):
                continue
            text = label.text().strip()
            if label.textFormat() == Qt.TextFormat.RichText or text.startswith("<"):
                text = QTextDocumentFragment.fromHtml(text).toPlainText()
            if text and _matches(terms, text):
                return [_SearchEntry(card.section or text, card.widget)]
        return []

    def _show_cards(self, cards):
        if cards == self._shown_cards:
            return
        # Move the live widgets. Restoring in source order keeps their original
        # slots and preserves edits, signals, and Apply/Cancel tracking.
        for card in self._shown_cards:
            hidden = card.widget.isHidden()
            card.source.insertWidget(card.index, card.widget)
            card.widget.setVisible(not hidden)
        for card in cards:
            self._groups[card.page_index][1].addWidget(card.widget)
            card.widget.show()
        self._shown_cards = cards
        visible_pages = {card.page_index for card in cards}
        for index, (group, _, _) in enumerate(self._groups):
            group.setVisible(index in visible_pages)

    def _sync_quick_visibility(self, *_):
        focus = QApplication.focusWidget()
        if not self._quick.count() or focus not in (self._edit, self._quick):
            self._quick.hide()
            return
        self._place_quick_results()
        self._quick.show()
        self._quick.raise_()

    def _place_quick_results(self):
        parent = self._quick.parentWidget()
        position = self._edit.mapTo(parent, QPoint(0, self._edit.height() + 4))
        height = sum(self._quick.sizeHintForRow(row) for row in range(self._quick.count()))
        height += 2 * (_RESULT_PADDING + 1)
        self._quick.setGeometry(position.x(), position.y(), self._edit.width(), height)

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._quick.isVisible():
            self._place_quick_results()

    def _activate(self, item):
        index = item.data(Qt.ItemDataRole.UserRole)
        if index is None:
            return
        self._quick.hide()
        self.setting_selected.emit(self._suggestions[index])

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() == QEvent.Type.KeyPress and self._edit.text().strip():
            key = event.key()
            if key == Qt.Key.Key_Escape:
                self.clear()
                self._edit.setFocus()
                return True
            if watched is self._edit and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                item = self._quick.currentItem()
                if item is not None:
                    self._activate(item)
                return True
            if watched is self._edit and self._quick.count() and key in (Qt.Key.Key_Down, Qt.Key.Key_Up):
                step = 1 if key == Qt.Key.Key_Down else -1
                row = max(0, min(self._quick.count() - 1, self._quick.currentRow() + step))
                self._quick.setCurrentRow(row)
                return True
        return super().eventFilter(watched, event)
