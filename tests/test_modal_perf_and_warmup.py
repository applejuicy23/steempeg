"""Unit tests for modal event suspension, app_events consolidation, and Settings warmup."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from PySide6.QtCore import QEvent, QObject, Qt, QSize
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
)

from steempeg.ui.app_events import (
    dispatch_app_event,
    install_app_filter,
    remove_app_filter,
    suspend_app_events,
)
from steempeg.ui.library.card_sizes import CARD_SIZE_BIG
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.settings_prefs import KEY_INTERFACE_SCALE
from steempeg.ui.settings_warmup import _SettingsSnapshot
from steempeg.ui.widgets.dialog_chrome import SteempegDialog
from steempeg.ui.widgets.quality_preset_dual_popup import QualityPresetDualPopup


def _app() -> QApplication:
    inst = QApplication.instance()
    if inst is None:
        inst = QApplication([])
    return inst


class _Recorder(QObject):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.events: list[tuple[object, QEvent.Type]] = []

    def eventFilter(self, watched, event) -> bool:  # noqa: N802
        self.events.append((watched, event.type()))
        return False


class TestAppEventsSuspension(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_suspend_is_reentrant_and_dispatch_delivers_show(self) -> None:
        app = _app()
        rec = _Recorder(app)
        install_app_filter(app, rec, QEvent.Type.Show)
        try:
            router = app._steempeg_app_events
            with patch.object(app, "removeEventFilter", wraps=app.removeEventFilter) as rem, \
                 patch.object(app, "installEventFilter", wraps=app.installEventFilter) as ins:
                with suspend_app_events(app):
                    self.assertEqual(router._suspend_depth, 1)
                    with suspend_app_events(app):
                        self.assertEqual(router._suspend_depth, 2)
                    self.assertEqual(router._suspend_depth, 1)
                self.assertEqual(router._suspend_depth, 0)
                rem.assert_called_once_with(router)
                ins.assert_called_once_with(router)

            dummy = QMainWindow()
            dispatch_app_event(app, dummy, QEvent(QEvent.Type.Show))
            self.assertEqual(len(rec.events), 1)
            self.assertIs(rec.events[0][0], dummy)
            self.assertEqual(rec.events[0][1], QEvent.Type.Show)
            dummy.deleteLater()
        finally:
            remove_app_filter(app, rec)

    def test_modal_dialog_skips_window_blocked_unblocked_and_emits_show(self) -> None:
        app = _app()
        rec = _Recorder(app)
        install_app_filter(
            app,
            rec,
            QEvent.Type.WindowBlocked,
            QEvent.Type.WindowUnblocked,
            QEvent.Type.Show,
        )
        win = QMainWindow()
        grid = QListWidget()
        grid.setViewMode(QListWidget.ViewMode.IconMode)
        win.setCentralWidget(grid)
        for i in range(40):
            it = QListWidgetItem()
            it.setSizeHint(QSize(254, 184))
            grid.addItem(it)
            grid.setItemWidget(it, ClipCard("WuWa", "24 Dec", "CLIP", "", "", i, card_size=CARD_SIZE_BIG))
        win.show()
        app.processEvents()

        dlg = SteempegDialog("About Test", win)
        dlg.setModal(True)
        rec.events.clear()
        try:
            dlg.show()
            app.processEvents()
            open_types = [t for _, t in rec.events]
            self.assertNotIn(QEvent.Type.WindowBlocked, open_types)
            self.assertTrue(
                any(w is dlg and t == QEvent.Type.Show for w, t in rec.events),
                f"Expected Show event for dialog, got {open_types}",
            )

            # Router must be re-installed while modal dialog is open.
            self.assertEqual(app._steempeg_app_events._suspend_depth, 0)

            rec.events.clear()
            dlg.hide()
            app.processEvents()
            close_types = [t for _, t in rec.events]
            self.assertNotIn(QEvent.Type.WindowUnblocked, close_types)
        finally:
            remove_app_filter(app, rec)
            dlg.deleteLater()
            win.close()
            win.deleteLater()


class TestDualPopupAppEvents(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_dual_popup_registers_on_app_events(self) -> None:
        app = _app()
        win = QMainWindow()
        combo = QComboBox(win)
        combo.addItem("1080p")
        combo.setItemData(0, {"kind": "standard", "name": "1080p"}, Qt.ItemDataRole.UserRole)
        popup = QualityPresetDualPopup(combo)
        router = getattr(app, "_steempeg_app_events", None)
        self.assertIsNotNone(router)
        press_listeners = [h() for h in router.routes.get(QEvent.Type.MouseButtonPress, ())]
        self.assertIn(popup, press_listeners)
        self.assertNotIn(QEvent.Type.WindowBlocked, router.routes)
        self.assertNotIn(QEvent.Type.WindowUnblocked, router.routes)
        popup.deleteLater()
        win.deleteLater()


class TestSettingsWarmupLiveScale(unittest.TestCase):
    def test_interface_scale_change_does_not_invalidate_snapshot(self) -> None:
        base = {KEY_INTERFACE_SCALE: 100, "ui_theme": "default"}
        snap = _SettingsSnapshot(base)
        # Simulate form reading both keys during warmup build.
        self.assertEqual(snap.get(KEY_INTERFACE_SCALE), 100)
        self.assertEqual(snap.get("ui_theme"), "default")

        # QT Live updates interface_scale in settings.json — warmup stays valid!
        updated = {KEY_INTERFACE_SCALE: 125, "ui_theme": "default"}
        self.assertTrue(snap.matches(updated))

        # sync_live_keys updates baseline cleanly.
        snap.sync_live_keys(updated)
        self.assertEqual(snap._original[KEY_INTERFACE_SCALE], 125)

        # Unrelated non-live preference change still invalidates snapshot.
        self.assertFalse(snap.matches({KEY_INTERFACE_SCALE: 125, "ui_theme": "dark"}))


if __name__ == "__main__":
    unittest.main()
