"""Customizable NLE-style player and timeline keyboard shortcuts.

Provides default bindings (``I``, ``O``, ``J``, ``S``, ``M``, ``T``),
normalization and collision deduplication, runtime storage, keyboard-layout
independent event matching (including Cyrillic QWERTY via native virtual keys
and a fallback map), and ``HotkeyCaptureButton`` for Settings.
"""
from __future__ import annotations

import logging
from typing import Mapping

from PySide6.QtCore import QEvent, Qt, Signal
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import QPushButton

from steempeg.ui import ui_theme as ut
from steempeg.ui.pro_appearance import set_accent_stylesheet

KEY_PLAYER_HOTKEYS = "player_hotkeys"

HOTKEY_ACTIONS: tuple[tuple[str, str, str, str], ...] = (
    (
        "trim_start",
        "Set Trim Start",
        "I",
        "Set the active trim segment start to the playhead (starts Trim Mode if off).",
    ),
    (
        "trim_end",
        "Set Trim End",
        "O",
        "Set the active trim segment end to the playhead (starts Trim Mode if off).",
    ),
    (
        "jump_trim_start",
        "Jump to Trim Start",
        "J",
        "Jump the playhead to the active trim segment start.",
    ),
    (
        "take_screenshot",
        "Take Screenshot",
        "S",
        "Save a screenshot of the current frame.",
    ),
    (
        "add_marker",
        "Add Marker",
        "M",
        "Add a user marker at the playhead.",
    ),
    (
        "add_trim_segment",
        "Add Trim Segment",
        "T",
        "Start Trim Mode or add a new Multi-Trim segment at the playhead.",
    ),
)

DEFAULT_PLAYER_HOTKEYS: dict[str, str] = {
    action_id: default_key for action_id, _label, default_key, _desc in HOTKEY_ACTIONS
}

HOTKEY_ACTION_LABELS: dict[str, str] = {
    action_id: label for action_id, label, _default_key, _desc in HOTKEY_ACTIONS
}

_RESERVED_SINGLE_KEYS = frozenset(
    {"space", "esc", "escape", "return", "enter", "tab", "backtab"}
)

_BARE_MODIFIER_KEYS = frozenset(
    {
        int(Qt.Key.Key_Shift),
        int(Qt.Key.Key_Control),
        int(Qt.Key.Key_Alt),
        int(Qt.Key.Key_Meta),
        int(Qt.Key.Key_AltGr),
        int(Qt.Key.Key_CapsLock),
        int(Qt.Key.Key_NumLock),
        int(Qt.Key.Key_ScrollLock),
    }
)

_CYRILLIC_TO_LATIN_QWERTY: dict[str, str] = {
    "Й": "Q",
    "Ц": "W",
    "У": "E",
    "К": "R",
    "Е": "T",
    "Н": "Y",
    "Г": "U",
    "Ш": "I",
    "Щ": "O",
    "З": "P",
    "Ф": "A",
    "Ы": "S",
    "В": "D",
    "А": "F",
    "П": "G",
    "Р": "H",
    "О": "J",
    "Л": "K",
    "Д": "L",
    "Я": "Z",
    "Ч": "X",
    "С": "C",
    "М": "V",
    "И": "B",
    "Т": "N",
    "Ь": "M",
}

_runtime_player_hotkeys: dict[str, str] = dict(DEFAULT_PLAYER_HOTKEYS)


def _is_reserved_binding(portable: str) -> bool:
    """True when ``portable`` is an unmodified key reserved for core UI controls."""
    return portable.strip().casefold() in _RESERVED_SINGLE_KEYS


def normalize_hotkey_binding(value: object | None) -> str:
    """Canonicalize a shortcut string via ``QKeySequence`` PortableText.

    Rejects multi-key chords, bare modifiers, and reserved unmodified keys.
    Returns ``""`` for empty, ``None``, or invalid bindings.
    """
    if value is None:
        return ""
    text = str(value).strip()
    if not text or "," in text:
        return ""
    seq = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if seq.isEmpty() or seq.count() != 1:
        return ""
    portable = seq.toString(QKeySequence.SequenceFormat.PortableText).strip()
    if not portable or "," in portable:
        return ""
    if portable.endswith("+") and portable not in {"+", "Ctrl++", "Alt++", "Shift++", "Meta++"}:
        return ""
    if _is_reserved_binding(portable):
        return ""
    return portable


def normalize_player_hotkeys(raw: object | None) -> dict[str, str]:
    """Merge ``raw`` bindings onto defaults, preserving explicit ``""`` unbinds.

    When two actions claim the same non-empty binding, the earlier action in
    ``HOTKEY_ACTIONS`` keeps it and the later action becomes unbound (``""``).
    """
    source: Mapping[str, object] = raw if isinstance(raw, Mapping) else {}
    result: dict[str, str] = {}
    used: set[str] = set()
    for action_id, _label, default_key, _desc in HOTKEY_ACTIONS:
        if action_id in source:
            raw_val = source.get(action_id)
            if raw_val is None or str(raw_val).strip() == "":
                candidate = ""
            else:
                candidate = normalize_hotkey_binding(raw_val)
        else:
            candidate = normalize_hotkey_binding(default_key)
        if candidate:
            fold = candidate.casefold()
            if fold in used:
                candidate = ""
            else:
                used.add(fold)
        result[action_id] = candidate
    return result


def load_player_hotkeys(settings: Mapping[str, object] | None) -> dict[str, str]:
    """Read and normalize player hotkeys from a settings dictionary."""
    raw = settings.get(KEY_PLAYER_HOTKEYS) if isinstance(settings, Mapping) else None
    return normalize_player_hotkeys(raw)


def get_player_hotkeys() -> dict[str, str]:
    """Return a copy of the active runtime player hotkey bindings."""
    return dict(_runtime_player_hotkeys)


def set_player_hotkeys(mapping: Mapping[str, object] | None) -> dict[str, str]:
    """Normalize and store active runtime player hotkey bindings."""
    global _runtime_player_hotkeys
    normalized = normalize_player_hotkeys(mapping)
    _runtime_player_hotkeys = normalized
    return dict(normalized)


def format_hotkey_display(binding: str) -> str:
    """Return a user-friendly display string for a stored portable binding."""
    text = str(binding or "").strip()
    if not text:
        return "Unbound"
    seq = QKeySequence.fromString(text, QKeySequence.SequenceFormat.PortableText)
    if seq.isEmpty():
        return text
    return seq.toString(QKeySequence.SequenceFormat.NativeText) or text


def _latin_key_for_event(event) -> int:
    """Return a Qt key code, mapping Cyrillic QWERTY keys to Latin equivalents."""
    key = int(event.key())
    if key <= 0 or key == int(Qt.Key.Key_unknown):
        return 0
    if 0x0400 <= key <= 0x04FF:
        nvk = int(getattr(event, "nativeVirtualKey", lambda: 0)() or 0)
        if 0x41 <= nvk <= 0x5A or 0x30 <= nvk <= 0x39:
            return nvk
        char = chr(key).upper()
        mapped = _CYRILLIC_TO_LATIN_QWERTY.get(char)
        if mapped:
            return ord(mapped)
    return key


def _modifiers_mask(mods) -> int:
    """Convert a PySide6 ``KeyboardModifiers`` flag object to a Qt int bitmask."""
    mask = 0
    if mods & Qt.KeyboardModifier.ControlModifier:
        mask |= Qt.KeyboardModifier.ControlModifier.value
    if mods & Qt.KeyboardModifier.AltModifier:
        mask |= Qt.KeyboardModifier.AltModifier.value
    if mods & Qt.KeyboardModifier.ShiftModifier:
        mask |= Qt.KeyboardModifier.ShiftModifier.value
    if mods & Qt.KeyboardModifier.MetaModifier:
        mask |= Qt.KeyboardModifier.MetaModifier.value
    return mask


def key_event_to_sequence_str(event) -> str:
    """Convert a Qt key event into a PortableText single-chord sequence string.

    Returns ``""`` for bare modifier keys or unknown keys.
    """
    key = _latin_key_for_event(event)
    if not key or key in _BARE_MODIFIER_KEYS:
        return ""
    combined = _modifiers_mask(event.modifiers()) | key
    seq = QKeySequence(combined)
    if seq.isEmpty():
        return ""
    portable = seq.toString(QKeySequence.SequenceFormat.PortableText).strip()
    if not portable or "," in portable:
        return ""
    return portable


def match_player_hotkey(
    event,
    bindings: Mapping[str, str] | None = None,
) -> str | None:
    """Return the matching hotkey action ID for ``event``, or ``None``.

    Ignores auto-repeated key events so holding a key does not spam markers or
    screenshots.
    """
    if hasattr(event, "isAutoRepeat") and event.isAutoRepeat():
        return None
    pressed = key_event_to_sequence_str(event)
    if not pressed:
        return None
    pressed_fold = pressed.casefold()
    table = bindings if bindings is not None else _runtime_player_hotkeys
    for action_id, _label, _default, _desc in HOTKEY_ACTIONS:
        bound = str(table.get(action_id) or "").strip()
        if bound and bound.casefold() == pressed_fold:
            return action_id
    return None


class HotkeyCaptureButton(QPushButton):
    """Push-button control that records a single keyboard shortcut on click."""

    binding_changed = Signal(str)

    def __init__(self, action_id: str, binding: str = "", parent=None) -> None:
        super().__init__(parent)
        self.action_id = action_id
        self._binding = normalize_hotkey_binding(binding)
        self._recording = False
        self._reject_note = ""
        self.setProperty("steempeg_hotkey_capture", True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMinimumWidth(148)
        self.setFixedHeight(32)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self._toggle_recording)
        self._refresh_label()
        self.apply_theme()

    def binding(self) -> str:
        """Return the stored PortableText shortcut string (or ``""`` if unbound)."""
        return self._binding

    def set_binding(self, value: object | None, *, emit: bool = True) -> None:
        """Update the stored binding and refresh the button text."""
        normalized = "" if value is None or str(value).strip() == "" else normalize_hotkey_binding(value)
        changed = normalized != self._binding
        self._binding = normalized
        self._reject_note = ""
        self._refresh_label()
        self.apply_theme()
        if emit and changed:
            self.binding_changed.emit(self._binding)

    def is_recording(self) -> bool:
        """True while awaiting the next key press."""
        return self._recording

    def start_recording(self) -> None:
        """Enter capture mode so the next key press sets this shortcut."""
        if self._recording:
            return
        self._recording = True
        self._reject_note = ""
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._refresh_label()
        self.apply_theme()

    def cancel_recording(self) -> None:
        """Exit capture mode without changing the stored binding."""
        if not self._recording:
            return
        self._recording = False
        self._reject_note = ""
        self._refresh_label()
        self.apply_theme()

    def _toggle_recording(self) -> None:
        if self._recording:
            self.cancel_recording()
        else:
            self.start_recording()

    def _refresh_label(self) -> None:
        if self._recording:
            self.setText(self._reject_note or "Press a key…")
        else:
            self.setText(format_hotkey_display(self._binding))

    def apply_theme(self) -> None:
        """Apply theme-aware pill styling for idle, unbound, and recording states."""
        p = ut.active_palette()
        if self._recording:
            qss = (
                f"QPushButton {{ background-color: {p.neo_nav_checked_bg}; "
                f"color: #ffffff; border: 2px solid {p.neo_nav_checked_border}; "
                "border-radius: 8px; padding: 0 12px; font-weight: 700; }}"
            )
        elif not self._binding:
            qss = (
                f"QPushButton {{ background-color: {p.button_secondary_bg}; "
                f"color: #888888; border: 1px solid {p.border_card}; "
                "border-radius: 8px; padding: 0 12px; font-weight: 600; }}"
                f"QPushButton:hover {{ border: 1px solid {p.neo_nav_hover_border}; color: #d0d0d0; }}"
            )
        else:
            qss = (
                f"QPushButton {{ background-color: {p.button_secondary_bg}; "
                f"color: #f0f0f0; border: 1px solid {p.border_card}; "
                "border-radius: 8px; padding: 0 12px; font-weight: 700; }}"
                f"QPushButton:hover {{ border: 1px solid {p.neo_nav_hover_border}; "
                f"background-color: {p.neo_nav_hover_bg}; }}"
            )
        set_accent_stylesheet(self, qss)

    def event(self, ev) -> bool:  # noqa: N802
        if self._recording and ev.type() == QEvent.Type.ShortcutOverride:
            ev.accept()
            return True
        return super().event(ev)

    def keyPressEvent(self, ev) -> None:  # noqa: N802
        if not self._recording:
            super().keyPressEvent(ev)
            return

        key = int(ev.key())
        mods = ev.modifiers()
        no_mods = not bool(
            mods
            & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.ShiftModifier
                | Qt.KeyboardModifier.MetaModifier
            )
        )
        if key == int(Qt.Key.Key_Escape):
            self.cancel_recording()
            ev.accept()
            return
        if no_mods and key in (int(Qt.Key.Key_Backspace), int(Qt.Key.Key_Delete)):
            self._recording = False
            self.set_binding("", emit=True)
            ev.accept()
            return
        if key in _BARE_MODIFIER_KEYS:
            ev.accept()
            return

        raw_seq = key_event_to_sequence_str(ev)
        if not raw_seq:
            ev.accept()
            return
        if _is_reserved_binding(raw_seq):
            self._reject_note = "Key reserved"
            self.setToolTip(
                f"{format_hotkey_display(raw_seq)} is reserved for core player controls."
            )
            self._refresh_label()
            logging.debug("Rejected reserved hotkey binding %s for %s", raw_seq, self.action_id)
            ev.accept()
            return

        normalized = normalize_hotkey_binding(raw_seq)
        if not normalized:
            self._reject_note = "Invalid key"
            self._refresh_label()
            ev.accept()
            return

        self._recording = False
        self._reject_note = ""
        self.set_binding(normalized, emit=True)
        ev.accept()

    def focusOutEvent(self, ev) -> None:  # noqa: N802
        if self._recording:
            self.cancel_recording()
        super().focusOutEvent(ev)
