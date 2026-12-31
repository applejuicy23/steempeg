"""Tests for QualityPresetDualPopup, combo drag-select, fringe guard, and Game Assets Manager."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from PIL import Image
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

from steempeg.core import games
from steempeg.core.game_asset_prefs import (
    get_game_banner_override,
    get_game_icon_override,
    import_custom_game_banner,
    import_custom_game_icon,
    reset_all_game_asset_overrides,
    set_game_asset_override,
)
from steempeg.ui.game_assets_dialog import GameAssetsManagerDialog
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup
from steempeg.ui.widgets.press_feedback import _FractionalDpiFringeGuard
from steempeg.ui.widgets.quality_preset_dual_popup import install_quality_preset_dual_popup


def _ensure_app() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication(sys.argv[:1])
    return app


def _make_dual_combo() -> tuple[QWidget, QComboBox]:
    owner = QWidget()
    owner.resize(900, 700)
    combo = QComboBox(owner)
    combo.setGeometry(40, 40, 260, 32)
    standard = [
        "Direct Copy (Lossless, 1440p)",
        "1440p (Very good Quality)",
        "1080p (Good Quality)",
        "720p (Mid Quality)",
        "480p (Bad Quality)",
        "360p (Very bad Quality)",
        "260p (Worst Quality)",
        "144p (Old VHS tape)",
    ]
    for label in standard:
        combo.addItem(label)
        combo.setItemData(combo.count() - 1, {"kind": "standard", "name": label}, Qt.ItemDataRole.UserRole)
    combo.addItem("Target File Size...")
    combo.setItemData(combo.count() - 1, {"kind": "target", "name": "Target File Size..."}, Qt.ItemDataRole.UserRole)
    for cname in ("TEST ONE", "Ultra Low Quality", "what a sigma"):
        combo.addItem(cname)
        combo.setItemData(combo.count() - 1, {"kind": "custom", "name": cname}, Qt.ItemDataRole.UserRole)
    combo.setCurrentIndex(0)
    install_quality_preset_dual_popup(combo)
    owner.show()
    _ensure_app().processEvents()
    return owner, combo


def _cleanup_dual_combo(owner: QWidget, combo: QComboBox) -> None:
    popup = getattr(combo, "_steempeg_dual_popup", None)
    app = QApplication.instance()
    if popup is not None:
        if app is not None:
            app.removeEventFilter(popup)
            try:
                app.applicationStateChanged.disconnect(popup._application_state_changed)
            except (RuntimeError, TypeError):
                pass
        popup.hide()
        popup.deleteLater()
    owner.close()
    owner.deleteLater()
    if app is not None:
        app.processEvents()


class TestQualityPresetDualPopup(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def test_popup_fits_all_standard_rows_without_clipping_or_scroll(self) -> None:
        owner, combo = _make_dual_combo()
        combo.showPopup()
        _ensure_app().processEvents()
        popup = combo._steempeg_dual_popup
        left = popup._left["list"]
        self.assertEqual(left.count(), 8)
        self.assertEqual(left.verticalScrollBarPolicy(), Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        last_rect = left.visualItemRect(left.item(7))
        self.assertLessEqual(last_rect.bottom(), left.viewport().height())
        _cleanup_dual_combo(owner, combo)

    def test_lmb_drag_release_commits_in_same_column(self) -> None:
        owner, combo = _make_dual_combo()
        combo.showPopup()
        _ensure_app().processEvents()
        popup = combo._steempeg_dual_popup
        left = popup._left["list"]
        vp = left.viewport()

        p0 = left.visualItemRect(left.item(0)).center()
        p5 = left.visualItemRect(left.item(5)).center()
        g0 = vp.mapToGlobal(p0)
        g5 = vp.mapToGlobal(p5)

        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(p0),
            QPointF(g0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(p5),
            QPointF(g5),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rel = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(p5),
            QPointF(g5),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        popup.eventFilter(vp, press)
        popup.eventFilter(vp, move)
        popup.eventFilter(vp, rel)

        self.assertEqual(combo.currentIndex(), 5)
        self.assertFalse(popup.isVisible())
        _cleanup_dual_combo(owner, combo)

    def test_lmb_drag_release_commits_across_columns(self) -> None:
        owner, combo = _make_dual_combo()
        combo.showPopup()
        _ensure_app().processEvents()
        popup = combo._steempeg_dual_popup
        left = popup._left["list"]
        right = popup._right["list"]
        lvp = left.viewport()
        rvp = right.viewport()

        p_left = left.visualItemRect(left.item(1)).center()
        p_right = right.visualItemRect(right.item(2)).center()
        g_left = lvp.mapToGlobal(p_left)
        g_right = rvp.mapToGlobal(p_right)

        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(p_left),
            QPointF(g_left),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move_on_popup = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(popup.mapFromGlobal(g_right)),
            QPointF(g_right),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rel_on_popup = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(popup.mapFromGlobal(g_right)),
            QPointF(g_right),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        popup.eventFilter(lvp, press)
        popup.mouseMoveEvent(move_on_popup)
        popup.mouseReleaseEvent(rel_on_popup)

        self.assertEqual(combo.currentText(), "Ultra Low Quality")
        self.assertFalse(popup.isVisible())
        _cleanup_dual_combo(owner, combo)


class TestStandardComboDragAndFringeGuard(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def test_standard_combo_drag_release_commits_new_row(self) -> None:
        combo = QComboBox()
        combo.addItems(["High", "Medium", "Low"])
        apply_dark_combo_popup(combo)
        combo.setCurrentIndex(0)
        view = combo.view()
        vp = view.viewport()
        filt = combo._steempeg_drag_release_filter
        view.resize(160, 120)

        p0 = view.visualRect(combo.model().index(0, 0)).center()
        p2 = view.visualRect(combo.model().index(2, 0)).center()
        press = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            QPointF(p0),
            QPointF(p0),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            QPointF(p2),
            QPointF(p2),
            Qt.MouseButton.NoButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        rel = QMouseEvent(
            QEvent.Type.MouseButtonRelease,
            QPointF(p2),
            QPointF(p2),
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        filt.eventFilter(vp, press)
        filt.eventFilter(vp, move)
        consumed = filt.eventFilter(vp, rel)
        self.assertTrue(consumed)
        self.assertEqual(combo.currentIndex(), 2)

    def test_fringe_guard_repaints_combobox_on_leave_and_focus_out(self) -> None:
        parent = QWidget()
        combo = QComboBox(parent)
        combo.setGeometry(10, 10, 120, 28)
        guard = _FractionalDpiFringeGuard()
        with mock.patch("steempeg.ui.widgets.press_feedback.repaint_widget_margin") as mock_rep:
            for ev_type in (QEvent.Type.Leave, QEvent.Type.HoverLeave, QEvent.Type.FocusOut):
                guard.eventFilter(combo, QEvent(ev_type))
            self.assertEqual(mock_rep.call_count, 3)


class TestGameAssetOverridesAndManager(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_app()

    def test_overrides_custom_import_and_path_routing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            # Populate synthetic low/high icon and banner files.
            for tier, sz in (("low", 32), ("high", 256)):
                p = games.icon_path_for_quality(tmp, "730", tier)
                os.makedirs(os.path.dirname(p), exist_ok=True)
                Image.new("RGBA", (sz, sz), (sz % 255, 80, 160, 255)).save(p, format="PNG")
            bp_low = games.banner_path_for_quality(tmp, "730", "low")
            os.makedirs(os.path.dirname(bp_low), exist_ok=True)
            Image.new("RGB", (384, 124), (20, 40, 80)).save(bp_low, format="JPEG")

            set_game_asset_override(tmp, "730", icon="low", banner="low")
            self.assertEqual(get_game_icon_override(tmp, "730"), "low")
            self.assertEqual(get_game_banner_override(tmp, "730"), "low")
            self.assertTrue(games.game_icon_cache_path(tmp, "730").endswith(os.path.join("low", "730.png")))
            self.assertTrue(games.game_banner_cache_path(tmp, "730").endswith(os.path.join("low", "730.jpg")))

            src_icon = os.path.join(tmp, "my_icon.png")
            src_banner = os.path.join(tmp, "my_banner.png")
            Image.new("RGBA", (400, 300), (255, 100, 200, 255)).save(src_icon, format="PNG")
            Image.new("RGB", (1200, 400), (10, 120, 90)).save(src_banner, format="PNG")

            dest_icon = import_custom_game_icon(tmp, "730", src_icon)
            dest_banner = import_custom_game_banner(tmp, "730", src_banner)
            self.assertIsNotNone(dest_icon)
            self.assertIsNotNone(dest_banner)
            self.assertEqual(get_game_icon_override(tmp, "730"), "custom")
            self.assertEqual(get_game_banner_override(tmp, "730"), "custom")
            self.assertEqual(games.game_icon_cache_path(tmp, "730"), dest_icon)
            self.assertEqual(games.game_banner_cache_path(tmp, "730"), dest_banner)
            with Image.open(dest_icon) as saved_icon:
                self.assertEqual(saved_icon.size, (256, 256))

            reset_all_game_asset_overrides(tmp)
            self.assertEqual(get_game_icon_override(tmp, "730"), "auto")
            self.assertEqual(get_game_banner_override(tmp, "730"), "auto")

    def test_manager_dialog_builds_filters_and_selects_tier(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = games.icon_path_for_quality(tmp, "3513350", "low")
            os.makedirs(os.path.dirname(p), exist_ok=True)
            Image.new("RGBA", (32, 32), (100, 200, 250, 255)).save(p, format="PNG")

            refreshed: list[str] = []
            fake_app = SimpleNamespace(
                cache_dir=tmp,
                games_cache={"3513350": "Wuthering Waves", "730": "Counter-Strike 2"},
                refresh_game_icon_shapes=lambda: refreshed.append("ok"),
            )
            dlg = GameAssetsManagerDialog(fake_app)
            self.assertEqual(dlg._table.rowCount(), 2)

            dlg._search.setText("wuthering")
            hidden_states = [dlg._table.isRowHidden(r) for r in range(dlg._table.rowCount())]
            self.assertEqual(hidden_states.count(False), 1)

            dlg._select_icon_tier("3513350", "low")
            self.assertEqual(get_game_icon_override(tmp, "3513350"), "low")
            self.assertEqual(refreshed, ["ok"])
            dlg.close()
            dlg.deleteLater()

    def test_manager_dialog_accepts_parent_widget_and_reads_game_names_cache(self) -> None:
        from PySide6.QtWidgets import QWidget

        with tempfile.TemporaryDirectory() as tmp:
            parent = QWidget()
            fake_app = SimpleNamespace(
                cache_dir=tmp,
                game_names_cache={"730": "Counter-Strike 2"},
                _collect_library_app_ids=lambda: {"730", "774171"},
                refresh_game_icon_shapes=lambda: None,
            )
            with mock.patch.object(
                games,
                "find_local_steam_game_name",
                side_effect=lambda aid: "Muse Dash" if aid == "774171" else None,
            ):
                dlg = GameAssetsManagerDialog(fake_app, parent=parent)
            try:
                self.assertEqual(dlg.windowTitle(), "Game Icons & Banners Manager")
                self.assertEqual(dlg._table.rowCount(), 2)
                self.assertEqual(
                    dlg._games_rows,
                    [("730", "Counter-Strike 2"), ("774171", "Muse Dash")],
                )
                self.assertGreater(dlg.content_layout.count(), 0)
            finally:
                dlg.close()
                dlg.deleteLater()
                parent.deleteLater()

    def test_settings_manage_game_assets_button_escapes_ampersand(self) -> None:
        settings_path = os.path.join(
            os.path.dirname(os.path.dirname(__file__)),
            "steempeg",
            "ui",
            "settings_dialog.py",
        )
        with open(settings_path, "r", encoding="utf-8") as handle:
            src = handle.read()
        self.assertIn('QPushButton("Manage Game Icons && Banners…")', src)
        self.assertNotIn('QPushButton("Manage Game Icons & Banners…")', src)


if __name__ == "__main__":
    unittest.main()
