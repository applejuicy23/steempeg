"""Regression tests for the application-wide filters used during modal transitions."""
import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget
from shiboken6 import delete

from steempeg.ui.app_events import install_app_filter, remove_app_filter
from steempeg.ui import window_chrome as chrome


class _Recorder(QObject):
    def __init__(self, calls, *, consume=False):
        super().__init__()
        self.calls = calls
        self.consume = consume

    def eventFilter(self, watched, event):
        self.calls.append((self, event.type()))
        return self.consume


class AppEventTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def listen(self, listener, *kinds):
        install_app_filter(self.app, listener, *kinds)
        self.addCleanup(remove_app_filter, self.app, listener)

    def test_modal_still_blocks_children_without_calling_input_filters(self):
        owner = QWidget()
        self.addCleanup(delete, owner)
        child = QLabel("child", owner)
        transitions = []
        observer = _Recorder(transitions)
        child.installEventFilter(observer)
        owner.show()
        dialog = QDialog(owner)
        dialog.setModal(True)
        calls = []
        self.listen(_Recorder(calls), QEvent.Type.KeyPress)
        dialog.show()
        self.assertIs(self.app.activeModalWidget(), dialog)
        dialog.reject()
        self.assertIn((observer, QEvent.Type.WindowBlocked), transitions)
        self.assertIn((observer, QEvent.Type.WindowUnblocked), transitions)
        self.assertEqual(calls, [])

    def test_priority_consumption_reinstall_and_removal(self):
        kind = QEvent.Type(QEvent.registerEventType())
        receiver = QObject()
        calls = []
        first = _Recorder(calls)
        second = _Recorder(calls, consume=True)
        self.listen(first, kind)
        self.listen(second, kind)
        self.app.sendEvent(receiver, QEvent(kind))
        self.assertEqual(calls, [(second, kind)])
        calls.clear()
        self.listen(first, kind)
        second.consume = False
        self.app.sendEvent(receiver, QEvent(kind))
        self.assertEqual(calls, [(first, kind), (second, kind)])
        calls.clear()
        remove_app_filter(self.app, first)
        delete(second)
        self.app.sendEvent(receiver, QEvent(kind))
        self.assertEqual(calls, [])

    def test_chrome_hit_test_tracks_visible_controls_without_enumerating_windows(self):
        from steempeg.ui.widgets.dialog_chrome import SteempegDialog

        dialog = SteempegDialog("Modal")
        self.addCleanup(delete, dialog)
        dialog.show()
        button = dialog._title_bar.btn_close
        pos = button.mapToGlobal(button.rect().center())
        with patch.object(QApplication, "topLevelWidgets", side_effect=AssertionError):
            chrome.refresh_traffic_lights_under_cursor_all()
            self.assertIs(chrome._traffic_light_at_global(pos), button)
            dialog.hide()
            self.assertIsNot(chrome._traffic_light_at_global(pos), button)

