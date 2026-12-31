"""Tests for customizable NLE player/timeline hotkeys (Issue #14)."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QLineEdit,
    QSpinBox,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from steempeg.ui import player_hotkeys as ph
from steempeg.ui.player.fullscreen import FullscreenEventFilter, _is_text_input_focused
from steempeg.ui.player.trim_and_seek import PlayerTrimSeekMixin
from steempeg.ui.player.trim_controller import TrimStateController


def _app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _key_press(
    key: Qt.Key | int,
    mods: Qt.KeyboardModifier = Qt.KeyboardModifier.NoModifier,
    text: str = "",
    *,
    auto_repeat: bool = False,
) -> QKeyEvent:
    return QKeyEvent(
        QEvent.Type.KeyPress,
        int(key),
        mods,
        text,
        auto_repeat,
    )


class _FakeCanvas:
    def __init__(self, duration_ms: int = 30_000, visual_ms: float = 5_000.0) -> None:
        self.trim_controller = TrimStateController(duration_ms=duration_ms)
        self.duration_ms = duration_ms
        self.visual_ms = visual_ms
        self.updated = 0

    @property
    def is_trim_mode(self) -> bool:
        return self.trim_controller.is_trim_mode

    def _clear_legacy_trim_staging(self) -> None:
        pass

    def update(self) -> None:
        self.updated += 1


class _FakeTimeline:
    def __init__(self, duration_ms: int = 30_000, visual_ms: float = 5_000.0) -> None:
        self.canvas = _FakeCanvas(duration_ms=duration_ms, visual_ms=visual_ms)
        self._enabled = True
        self.jumped_to: list[float] = []

    def isEnabled(self) -> bool:
        return self._enabled

    @property
    def trim_start_ms(self) -> float:
        return float(self.canvas.trim_controller.active_start_ms)

    def enable_trim_mode(self) -> None:
        self.canvas.trim_controller.enable_default(self.canvas.visual_ms)

    def force_jump(self, ms: float) -> None:
        self.jumped_to.append(float(ms))
        self.canvas.visual_ms = float(ms)


class _FakePlayer(PlayerTrimSeekMixin):
    def __init__(self, duration_ms: int = 30_000, visual_ms: float = 5_000.0) -> None:
        self.custom_timeline = _FakeTimeline(duration_ms=duration_ms, visual_ms=visual_ms)
        self._is_closing = False
        self.is_fullscreen = False
        self.ui = None
        self.player_footer_frame = None
        self._trim_advanced_dlg = None
        self.trim_active: list[bool] = []
        self.screenshots = 0
        self.markers = 0
        self.play_toggles = 0
        self.has_media = True

    def _set_trim_button_active(self, active: bool) -> None:
        self.trim_active.append(bool(active))

    def _mpv_has_media(self) -> bool:
        return self.has_media

    def take_screenshot(self) -> None:
        self.screenshots += 1

    def add_user_marker(self) -> None:
        self.markers += 1

    def toggle_play(self) -> None:
        self.play_toggles += 1


class PlayerHotkeysUnitTest(unittest.TestCase):
    def setUp(self) -> None:
        _app()
        self._prev = ph.get_player_hotkeys()
        ph.set_player_hotkeys(ph.DEFAULT_PLAYER_HOTKEYS)

    def tearDown(self) -> None:
        ph.set_player_hotkeys(self._prev)

    def test_defaults_and_explicit_unbind(self) -> None:
        self.assertEqual(
            ph.DEFAULT_PLAYER_HOTKEYS,
            {
                "trim_start": "I",
                "trim_end": "O",
                "jump_trim_start": "J",
                "take_screenshot": "S",
                "add_marker": "M",
                "add_trim_segment": "T",
            },
        )
        normalized = ph.normalize_player_hotkeys({"add_marker": "", "trim_start": "ctrl+i"})
        self.assertEqual(normalized["add_marker"], "")
        self.assertEqual(normalized["trim_start"], "Ctrl+I")
        self.assertEqual(normalized["trim_end"], "O")

    def test_conflict_dedup_and_reserved_rejection(self) -> None:
        normalized = ph.normalize_player_hotkeys({"trim_start": "M", "add_marker": "M"})
        self.assertEqual(normalized["trim_start"], "M")
        self.assertEqual(normalized["add_marker"], "")
        self.assertEqual(ph.normalize_hotkey_binding("Space"), "")
        self.assertEqual(ph.normalize_hotkey_binding("Esc"), "")
        self.assertEqual(ph.normalize_hotkey_binding("Return"), "")
        self.assertEqual(ph.normalize_hotkey_binding("Tab"), "")
        self.assertEqual(ph.normalize_hotkey_binding("Ctrl+K, Ctrl+C"), "")

    def test_cyrillic_qwerty_layout_matching(self) -> None:
        # 'Ш' -> I, 'Щ' -> O, 'О' -> J, 'Ы' -> S, 'Ь' -> M, 'Е' -> T
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("Ш"), text="ш")), "trim_start")
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("Щ"), text="щ")), "trim_end")
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("О"), text="о")), "jump_trim_start")
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("Ы"), text="ы")), "take_screenshot")
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("Ь"), text="ь")), "add_marker")
        self.assertEqual(ph.match_player_hotkey(_key_press(ord("Е"), text="е")), "add_trim_segment")

    def test_auto_repeat_ignored(self) -> None:
        self.assertIsNone(ph.match_player_hotkey(_key_press(Qt.Key.Key_M, auto_repeat=True)))

    def test_dispatch_auto_enables_trim_and_targets_active_segment(self) -> None:
        host = _FakePlayer(duration_ms=30_000, visual_ms=5_000.0)
        filt = FullscreenEventFilter(host)

        # I auto-enables Trim Mode from playhead (5s) to clip end (30s).
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_I)))
        self.assertTrue(host.custom_timeline.canvas.is_trim_mode)
        self.assertEqual(host.custom_timeline.canvas.trim_controller.active_start_ms, 5_000)
        self.assertEqual(host.custom_timeline.canvas.trim_controller.active_end_ms, 30_000)

        # O moves active segment end to 12s.
        host.custom_timeline.canvas.visual_ms = 12_000.0
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_O)))
        self.assertEqual(host.custom_timeline.canvas.trim_controller.active_end_ms, 12_000)

        # T adds a second Multi-Trim segment in free space (e.g. at 20s) and activates it.
        host.custom_timeline.canvas.visual_ms = 20_000.0
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_T)))
        self.assertEqual(len(host.custom_timeline.canvas.trim_controller.segments), 2)
        seg2 = host.custom_timeline.canvas.trim_controller.active_segment
        assert seg2 is not None

        # I/O/J now target the active (second) segment only.
        host.custom_timeline.canvas.visual_ms = seg2.start_ms + 1_000
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_I)))
        self.assertEqual(
            host.custom_timeline.canvas.trim_controller.active_start_ms, seg2.start_ms + 1_000
        )
        host.custom_timeline.canvas.visual_ms = 28_000.0
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_J)))
        self.assertEqual(host.custom_timeline.jumped_to[-1], seg2.start_ms + 1_000)

        # S and M invoke screenshot and marker handlers.
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_S)))
        self.assertTrue(filt.eventFilter(host, _key_press(Qt.Key.Key_M)))
        self.assertEqual(host.screenshots, 1)
        self.assertEqual(host.markers, 1)

    def test_text_inputs_and_capture_button_suppress_global_hotkeys(self) -> None:
        app = _app()
        host = _FakePlayer()
        filt = FullscreenEventFilter(host)

        combo_edit = QComboBox()
        combo_edit.setEditable(True)
        widgets = (
            QLineEdit(),
            QTextEdit(),
            QSpinBox(),
            combo_edit,
            ph.HotkeyCaptureButton("add_marker", "M"),
        )
        for w in widgets:
            self.assertTrue(_is_text_input_focused(w), type(w).__name__)
            with patch.object(QApplication, "focusWidget", return_value=w):
                self.assertFalse(filt.eventFilter(host, _key_press(Qt.Key.Key_M)))
                self.assertFalse(filt.eventFilter(host, _key_press(Qt.Key.Key_Space)))
        self.assertEqual(host.markers, 0)
        self.assertEqual(host.play_toggles, 0)

    def test_capture_button_record_cancel_clear_and_reject_reserved(self) -> None:
        btn = ph.HotkeyCaptureButton("add_marker", "M")
        seen: list[str] = []
        btn.binding_changed.connect(seen.append)

        # Esc cancels without changing.
        btn.start_recording()
        self.assertTrue(btn.is_recording())
        btn.keyPressEvent(_key_press(Qt.Key.Key_Escape))
        self.assertFalse(btn.is_recording())
        self.assertEqual(btn.binding(), "M")

        # Reserved Space is rejected and stays in recording mode.
        btn.start_recording()
        btn.keyPressEvent(_key_press(Qt.Key.Key_Space))
        self.assertTrue(btn.is_recording())
        self.assertEqual(btn.binding(), "M")

        # Ctrl+Shift+M records cleanly.
        btn.keyPressEvent(
            _key_press(
                Qt.Key.Key_M,
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
            )
        )
        self.assertFalse(btn.is_recording())
        self.assertEqual(btn.binding(), "Ctrl+Shift+M")

        # Backspace clears binding.
        btn.start_recording()
        btn.keyPressEvent(_key_press(Qt.Key.Key_Backspace))
        self.assertFalse(btn.is_recording())
        self.assertEqual(btn.binding(), "")
        self.assertEqual(seen, ["Ctrl+Shift+M", ""])

    def test_settings_general_hosts_shortcuts_without_extra_tab(self) -> None:
        from steempeg.ui.settings_dialog import SettingsDialog

        class _FakeHost(QWidget):
            def __init__(self) -> None:
                super().__init__()
                self.saved: dict = {}
                self.cache_dir = ""
                self.screenshots_dir = ""

            def load_user_settings(self) -> dict:
                return dict(self.saved)

            def save_user_settings(self, key: str, value) -> bool:
                self.saved[key] = value
                return True

        host = _FakeHost()
        dlg = SettingsDialog(host)
        try:
            # No new tab: General stays page 0 and contains all 6 shortcut buttons.
            page_titles = [title for title, _w, _l in dlg._settings_pages]
            self.assertEqual(page_titles[0], "General")
            self.assertNotIn("Shortcuts", page_titles)
            self.assertNotIn("Hotkeys", page_titles)
            self.assertEqual(set(dlg._hotkey_buttons), set(ph.DEFAULT_PLAYER_HOTKEYS))
            general_page = dlg._settings_pages[0][1]
            for btn in dlg._hotkey_buttons.values():
                self.assertTrue(general_page.isAncestorOf(btn))

            self.assertFalse(dlg._btn_apply.isEnabled())
            self.assertFalse(dlg._btn_reset_hotkeys.isEnabled())
            # No parentless top-level window was spawned while building the form.
            self.assertIsNotNone(dlg._hotkey_status_label.parentWidget())
            self.assertTrue(dlg._hotkey_status_label.isHidden())
            self.assertIsNotNone(dlg._deck_style_host.parentWidget())
            self.assertIsNotNone(dlg._export_folder_hint.parentWidget())

            # Assign M to Set Trim Start -> clears Add Marker + marks form dirty.
            dlg._hotkey_buttons["trim_start"].set_binding("M", emit=True)
            self.assertEqual(dlg._hotkey_buttons["add_marker"].binding(), "")
            self.assertFalse(dlg._hotkey_status_label.isHidden())
            self.assertTrue(dlg._btn_apply.isEnabled())
            self.assertTrue(dlg._btn_reset_hotkeys.isEnabled())

            # Cancel rolls back edits.
            dlg.reject()
            self.assertEqual(dlg._hotkey_buttons["trim_start"].binding(), "I")
            self.assertEqual(dlg._hotkey_buttons["add_marker"].binding(), "M")
            self.assertFalse(dlg._btn_apply.isEnabled())

            # Edit + Apply persists and updates runtime table.
            dlg._hotkey_buttons["take_screenshot"].set_binding("F9", emit=True)
            dlg._btn_apply.click()
            self.assertEqual(host.saved[ph.KEY_PLAYER_HOTKEYS]["take_screenshot"], "F9")
            self.assertEqual(ph.get_player_hotkeys()["take_screenshot"], "F9")
            self.assertFalse(dlg._btn_apply.isEnabled())

            # Reset restores defaults and marks dirty again.
            dlg._reset_player_hotkeys()
            self.assertEqual(dlg._hotkey_buttons["take_screenshot"].binding(), "S")
            self.assertTrue(dlg._btn_apply.isEnabled())

            # Keyboard shortcuts help ? sits inline next to the section title,
            # search still indexes the section, Reset is right-aligned, and
            # the duplicate "Restart app" button inside General is gone.
            from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton
            from steempeg.ui.widgets.setting_help import SettingHelpButton

            ks_label = next(
                lbl for lbl in general_page.findChildren(QLabel)
                if lbl.text() == "Keyboard shortcuts"
            )
            ks_row = ks_label.parentWidget()
            self.assertIsNotNone(ks_row)
            self.assertIsInstance(ks_row.layout(), QHBoxLayout)
            help_btns = ks_row.findChildren(SettingHelpButton)
            self.assertEqual(len(help_btns), 1)
            self.assertTrue(help_btns[0].property("help_placed"))
            self.assertEqual(help_btns[0]._help_title, "Keyboard shortcuts")

            ks_cards = [c for c in dlg._settings_search._cards if c.section == "Keyboard shortcuts"]
            self.assertEqual(len(ks_cards), 1)

            reset_parent_layouts = [
                lay for lay in general_page.findChildren(QHBoxLayout)
                if lay.indexOf(dlg._btn_reset_hotkeys) >= 0
            ]
            self.assertEqual(len(reset_parent_layouts), 1)
            reset_lay = reset_parent_layouts[0]
            btn_idx = reset_lay.indexOf(dlg._btn_reset_hotkeys)
            self.assertGreater(btn_idx, 0)
            self.assertIsNotNone(reset_lay.itemAt(btn_idx - 1).spacerItem())

            self.assertEqual(
                [b for b in dlg.findChildren(QPushButton) if b.text() == "Restart app"],
                [],
            )
            self.assertEqual(dlg._btn_restart.accessibleName(), "Restart")
        finally:
            dlg.close()
            dlg.deleteLater()


if __name__ == "__main__":
    unittest.main()
