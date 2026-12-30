"""A global event filter for immersive player mode and player hotkeys.

Created with the application instance, it watches every event: Space toggles
play/pause unless a text field has focus, Escape leaves immersive mode, mouse movement
wakes the floating controls, and minimizing the window hides the timeline preview.
"""
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeySequence
from PySide6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QLineEdit,
    QPlainTextEdit,
    QTextEdit,
)

from steempeg.ui.app_events import install_app_filter

_PLAYER_INPUT_EVENTS = frozenset((
    QEvent.Type.ApplicationStateChange,
    QEvent.Type.KeyPress,
    QEvent.Type.ShortcutOverride,
    QEvent.Type.MouseMove,
))


def _is_text_input_focused(widget) -> bool:
    """True when focus is inside a widget with its own text editing / hotkey capture."""
    if widget is None:
        return False
    if bool(widget.property("steempeg_hotkey_capture")):
        return True
    if isinstance(widget, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
        return True
    return isinstance(widget, QComboBox) and widget.isEditable()


def _match_trim_history_key(event) -> str | None:
    """Return ``'undo'``, ``'redo'``, or ``None`` for a Qt key event."""
    mods = event.modifiers()
    if mods & Qt.KeyboardModifier.AltModifier:
        return None
    ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)

    if event.matches(QKeySequence.StandardKey.Redo):
        return "redo"
    if ctrl and event.key() == Qt.Key.Key_Y and not shift:
        return "redo"
    if ctrl and shift and event.key() == Qt.Key.Key_Z:
        return "redo"
    if event.matches(QKeySequence.StandardKey.Undo):
        return "undo"
    if ctrl and not shift and event.key() == Qt.Key.Key_Z:
        return "undo"
    return None


class FullscreenEventFilter(QObject):
    """ Global radar for hotkeys and fullscreen control. """
    def __init__(self, app_instance):
        super().__init__()
        self.app_instance = app_instance

    def install(self, app):
        install_app_filter(app, self, *_PLAYER_INPUT_EVENTS)

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind not in _PLAYER_INPUT_EVENTS:
            return False
        if getattr(self.app_instance, '_is_closing', False):
            return False

        # Hide preview when minimizing the window
        if kind == QEvent.Type.ApplicationStateChange:
            if QApplication.instance().applicationState() != Qt.ApplicationState.ApplicationActive:
                if hasattr(self.app_instance, 'custom_timeline') and hasattr(self.app_instance.custom_timeline, 'preview_widget'):
                    self.app_instance.custom_timeline.preview_widget.hide()

        # GLOBAL KEYBOARD INTERCEPTION (WORKS EVERYWHERE)
        if kind in (QEvent.Type.KeyPress, QEvent.Type.ShortcutOverride):
            active = QApplication.activeWindow()
            if active is not None and active.property("steempeg_independent_player"):
                return False  # Its own Space / Escape shortcuts control only that player.
            # Alt+F4: close the main shell. Needed when Windows does not map the
            # combo to SC_CLOSE (custom chrome / focus on a Qt child without a
            # system menu). Win32 native filter covers embedded mpv HWNDs.
            if (
                event.key() == Qt.Key.Key_F4
                and event.modifiers() & Qt.KeyboardModifier.AltModifier
            ):
                if QApplication.activeModalWidget() is not None:
                    return False
                if QApplication.activePopupWidget() is not None:
                    return False
                ui = getattr(self.app_instance, "ui", None)
                if ui is not None and QApplication.activeWindow() not in (None, ui):
                    return False
                if kind == QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True
                if ui is not None:
                    ui.close()
                    return True

        if kind == QEvent.Type.KeyPress:
            # 1. SPACE: Play / Pause
            if event.key() == Qt.Key_Space:
                focus_w = QApplication.focusWidget()
                # Protection: Pass Space through when typing or capturing a hotkey.
                if not _is_text_input_focused(focus_w):
                    self.app_instance.toggle_play()
                    return True  # Consume the event to prevent accidental activation of the highlighted button

            # 2. ESC: leave fullscreen, but NEVER let it close the main window
            elif event.key() == Qt.Key_Escape:
                # A stuck immersive transition cover (top-level Tool) can outlive
                # is_fullscreen and eat the screen — always drop it on Esc first.
                cover = getattr(self.app_instance, '_immersive_transition_cover', None)
                cover_was_up = cover is not None and cover.isVisible()
                if cover_was_up and hasattr(self.app_instance, '_hide_immersive_transition_cover'):
                    self.app_instance._hide_immersive_transition_cover()
                if getattr(self.app_instance, 'is_fullscreen', False):
                    self.app_instance.toggle_fullscreen()
                    return True
                if cover_was_up:
                    # Exit path died with is_fullscreen already False — Esc recovers.
                    return True
                # Let child popups / modal dialogs (About, file picker, marker input,
                # combo dropdowns) keep their own Esc-to-close behavior.
                if QApplication.activePopupWidget() is not None:
                    return False
                modal = QApplication.activeModalWidget()
                main_ui = getattr(self.app_instance, 'ui', None)
                if modal is not None and modal is not main_ui:
                    return False
                # Swallow Esc aimed at the main window so QDialog.reject() can't fire.
                return True

            # 3. CTRL+Z / CTRL+Y / CTRL+SHIFT+Z: Trim Undo / Redo
            hist_action = _match_trim_history_key(event)
            if hist_action is not None:
                if (
                    QApplication.activeModalWidget() is None
                    and QApplication.activePopupWidget() is None
                    and not _is_text_input_focused(QApplication.focusWidget())
                ):
                    ui = getattr(self.app_instance, "ui", None)
                    footer = getattr(self.app_instance, "player_footer_frame", None)
                    ta_dlg = getattr(self.app_instance, "_trim_advanced_dlg", None)
                    active_win = QApplication.activeWindow()
                    allowed_wins = tuple(w for w in (ui, footer, ta_dlg) if w is not None)
                    if active_win is None or active_win in allowed_wins:
                        fn_name = "undo_trim" if hist_action == "undo" else "redo_trim"
                        handler = getattr(self.app_instance, fn_name, None)
                        if callable(handler) and handler():
                            return True

            # 4. Customizable NLE player/timeline hotkeys (I/O/J/S/M/T defaults)
            if (
                QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None
                and not _is_text_input_focused(QApplication.focusWidget())
            ):
                ui = getattr(self.app_instance, "ui", None)
                footer = getattr(self.app_instance, "player_footer_frame", None)
                ta_dlg = getattr(self.app_instance, "_trim_advanced_dlg", None)
                active_win = QApplication.activeWindow()
                allowed_wins = tuple(w for w in (ui, footer, ta_dlg) if w is not None)
                if active_win is None or active_win in allowed_wins:
                    from steempeg.ui.player_hotkeys import match_player_hotkey

                    action_id = match_player_hotkey(event)
                    if action_id is not None:
                        dispatcher = getattr(self.app_instance, "dispatch_player_hotkey", None)
                        if callable(dispatcher) and dispatcher(action_id):
                            return True

        # MOUSE LOGIC (FULLSCREEN ONLY)
        if getattr(self.app_instance, 'is_fullscreen', False):
            if kind == QEvent.Type.MouseMove:
                self.app_instance.wake_up_fullscreen_controls()

        return False
