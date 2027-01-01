"""Regression tests for dead-clip recovery dialogs, 5s salvage check, and festive logos."""
from __future__ import annotations

from datetime import date
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from PIL import Image
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QTextEdit

from steempeg.infra.bundled_assets import BUNDLED_ASSET_FILES
from steempeg.ui.dead_clip_dialogs import (
    DeadClipOfferDialog,
    DeadClipSalvageDialog,
    DeadClipSalvageFailedDialog,
    DeadClipSalvageVerifyDialog,
    DeadClipVerdictDialog,
)
from steempeg.ui.library.clips_health_and_salvage import (
    _SALVAGE_VERIFY_DELAY_MS,
    LibraryHealthSalvageMixin,
)
from steempeg.ui.pro_appearance import (
    KEY_PRO_ACCENT_COLOR,
    KEY_PRO_RED_ACCENTS,
    KEY_PRO_RED_LOGO,
    apply_pro_appearance,
    is_festive_season,
    seasonal_about_egg_asset,
    themed_asset_path,
)

_ROOT = Path(__file__).resolve().parent.parent
_ASSETS = _ROOT / "assets"

_NEW_ASSETS = (
    "dororo_chupi.png",
    "itsfine_chupi.png",
    "investigation_phoebechupi.png",
    "chupi_error.png",
    "chupi_success.png",
    "logochristmas.png",
    "logochristmas.ico",
    "phibechibeegg_newyear.png",
)


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _DummySalvageHost(LibraryHealthSalvageMixin):
    def __init__(self, clip_dir: str, player) -> None:
        self.ui = None
        self.player = player
        self._preview_clip_path = clip_dir
        self._salvage_verify_pending = None
        self._salvage_verify_shown = False
        self._salvage_playback_evidence = {}
        self._salvage_build_notes = {
            os.path.normpath(clip_dir): {
                "manifest_path": os.path.join(clip_dir, "session_salvage.mpd"),
                "init_source": "borrowed library donor (healthy_clip)",
                "chunk_count": 12,
                "initial_issues": ["Missing or corrupt video init segment (init-stream0.m4s)"],
            }
        }

    def get_clip_health_report(self, _clip_path: str):
        return SimpleNamespace(issues=["Missing or corrupt video init segment (init-stream0.m4s)"])


class TestFestiveSeasonalAssets(unittest.TestCase):
    def tearDown(self) -> None:
        apply_pro_appearance(False, {})

    def test_new_assets_exist_and_are_bundled(self) -> None:
        for name in _NEW_ASSETS:
            self.assertIn(name, BUNDLED_ASSET_FILES, f"{name} missing from BUNDLED_ASSET_FILES")
            self.assertTrue((_ASSETS / name).is_file(), f"assets/{name} missing on disk")

        with Image.open(_ASSETS / "logochristmas.ico") as ico:
            sizes = set(ico.info.get("sizes") or ())
            self.assertTrue({(16, 16), (32, 32), (48, 48), (256, 256)}.issubset(sizes))

    def test_festive_season_date_boundaries(self) -> None:
        self.assertFalse(is_festive_season(date(2026, 12, 24)))
        self.assertTrue(is_festive_season(date(2026, 12, 25)))
        self.assertTrue(is_festive_season(date(2026, 12, 30)))
        self.assertTrue(is_festive_season(date(2026, 12, 31)))
        self.assertTrue(is_festive_season(date(2027, 1, 1)))
        self.assertTrue(is_festive_season(date(2027, 1, 15)))
        self.assertFalse(is_festive_season(date(2027, 1, 16)))
        self.assertFalse(is_festive_season(date(2027, 7, 4)))

    def test_themed_logo_and_egg_switch_seasonally_over_pro(self) -> None:
        from colorsys import rgb_to_hsv

        apply_pro_appearance(False, {})
        with patch("steempeg.ui.pro_appearance.is_festive_season", return_value=True):
            self.assertEqual(os.path.basename(themed_asset_path("logo.png")), "logochristmas.png")
            self.assertEqual(os.path.basename(themed_asset_path("logo.ico")), "logochristmas.ico")
            self.assertEqual(seasonal_about_egg_asset(), "phibechibeegg_newyear.png")

        with tempfile.TemporaryDirectory() as tmp:
            for color in ("#d64545", "#3daee9"):
                apply_pro_appearance(
                    True,
                    {
                        KEY_PRO_RED_ACCENTS: True,
                        KEY_PRO_RED_LOGO: True,
                        KEY_PRO_ACCENT_COLOR: color,
                    },
                )
                with (
                    patch("steempeg.ui.pro_appearance.is_festive_season", return_value=True),
                    patch("steempeg.ui.pro_artwork._artwork_directory_path", return_value=Path(tmp)),
                ):
                    tinted_png = themed_asset_path("logo.png")
                    tinted_ico = themed_asset_path("logo.ico")
                    self.assertTrue(os.path.basename(tinted_png).startswith(f"logochristmas_{color[1:]}_v2_"))
                    self.assertTrue(os.path.basename(tinted_ico).startswith(f"logochristmas_{color[1:]}_v2_"))
                    self.assertTrue(os.path.isfile(tinted_png))
                    self.assertTrue(os.path.isfile(tinted_ico))
                    self.assertEqual(seasonal_about_egg_asset(), "phibechibeegg_newyear.png")

                    # Verify purple ring recolored while Santa hat red/white/black stayed untouched.
                    with (
                        Image.open(_ASSETS / "logochristmas.png").convert("RGBA") as orig,
                        Image.open(tinted_png).convert("RGBA") as tinted,
                    ):
                        self.assertEqual(orig.size, tinted.size)
                        o_px = orig.load()
                        t_px = tinted.load()
                        w, h = orig.size
                        ring_changed = 0
                        hat_changed = 0
                        for y in range(0, h, 4):
                            for x in range(0, w, 4):
                                r, g, b, a = o_px[x, y]
                                if a < 100:
                                    continue
                                hue, sat, val = rgb_to_hsv(r / 255, g / 255, b / 255)
                                tr, tg, tb, _ta = t_px[x, y]
                                if y < int(h * 0.25) or val < 0.15:
                                    # Allow tiny trilinear interpolation bleed (<=5/255) from the 33x33x33 LUT.
                                    if max(abs(r - tr), abs(g - tg), abs(b - tb)) > 5:
                                        hat_changed += 1
                                elif 0.64 <= hue <= 0.86 and sat >= 0.20 and val >= 0.35:
                                    if (r, g, b) != (tr, tg, tb):
                                        ring_changed += 1
                        self.assertGreater(ring_changed, 50, f"Expected ring pixels tinted for {color}")
                        self.assertEqual(hat_changed, 0, f"Hat/dark pixels altered for {color}")

        apply_pro_appearance(
            True,
            {
                KEY_PRO_RED_ACCENTS: True,
                KEY_PRO_RED_LOGO: True,
                KEY_PRO_ACCENT_COLOR: "#d64545",
            },
        )
        with patch("steempeg.ui.pro_appearance.is_festive_season", return_value=False):
            self.assertEqual(os.path.basename(themed_asset_path("logo.png")), "logo_pro.png")
            self.assertEqual(os.path.basename(themed_asset_path("logo.ico")), "logo_pro.ico")
            self.assertEqual(seasonal_about_egg_asset(), "phibechipeegg.png")


class TestDeadClipDialogs(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def tearDown(self) -> None:
        apply_pro_appearance(False, {})

    def _has_pixmap(self, widget) -> bool:
        return any(lbl.pixmap() is not None and not lbl.pixmap().isNull()
                   for lbl in widget.findChildren(QLabel))

    def test_all_dialogs_render_mascots_and_pro_accents(self) -> None:
        apply_pro_appearance(
            True,
            {
                KEY_PRO_RED_ACCENTS: True,
                KEY_PRO_RED_LOGO: True,
                KEY_PRO_ACCENT_COLOR: "#d64545",
            },
        )
        dialogs = [
            DeadClipOfferDialog(["Missing init segment"]),
            DeadClipSalvageDialog(),
            DeadClipSalvageFailedDialog(),
            DeadClipSalvageVerifyDialog(),
            DeadClipVerdictDialog(verified=True, report_log="VERDICT: PASS — ok"),
            DeadClipVerdictDialog(verified=False, report_log="VERDICT: FAIL — idle"),
        ]
        for dlg in dialogs:
            self.assertTrue(self._has_pixmap(dlg), f"Missing mascot pixmap in {type(dlg).__name__}")
            qss = dlg._shell.styleSheet().lower()
            self.assertNotIn("#4a3d66", qss, f"Un-tinted purple button bg in {type(dlg).__name__}")
            self.assertNotIn("#b29ae7", qss, f"Un-tinted purple accent in {type(dlg).__name__}")
            dlg.deleteLater()

    def test_verdict_dialog_toggles_and_copies_log(self) -> None:
        log_text = "Clip: demo\nDecoded resolution: 1920x1080\nVERDICT: PASS"
        dlg = DeadClipVerdictDialog(verified=True, report_log=log_text)
        edit = dlg.findChild(QTextEdit)
        toggle = dlg.findChild(QPushButton, "ErrorLogToggle")
        self.assertIsNotNone(edit)
        self.assertIsNotNone(toggle)
        self.assertEqual(edit.toPlainText(), log_text)
        self.assertEqual(edit.objectName(), "VerdictLogSuccess")
        self.assertTrue(dlg._log_visible)
        self.assertFalse(edit.isHidden())

        toggle.click()
        self.assertFalse(dlg._log_visible)
        self.assertTrue(edit.isHidden())
        self.assertEqual(toggle.text(), "Show investigation log")

        toggle.click()
        self.assertTrue(dlg._log_visible)
        self.assertFalse(edit.isHidden())
        self.assertEqual(toggle.text(), "Hide investigation log")

        dlg._copy_log()
        self.assertEqual(QApplication.clipboard().text(), log_text)
        self.assertEqual(dlg._btn_copy.text(), "Copied!")
        dlg.deleteLater()


class TestSalvageFiveSecondInvestigation(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def test_delay_constant_and_timer_cancel_on_switch(self) -> None:
        self.assertEqual(_SALVAGE_VERIFY_DELAY_MS, 5000)
        with tempfile.TemporaryDirectory() as tmp:
            player = SimpleNamespace(
                idle_active=False, eof_reached=False, path="", width=1280, height=720,
                time_pos=0.5, duration=10.0,
            )
            host = _DummySalvageHost(tmp, player)
            host._reset_salvage_playback_evidence(tmp)
            host._salvage_verify_pending = os.path.normpath(tmp)
            host._schedule_salvage_verification(tmp)
            self.assertIsNotNone(host._salvage_verify_timer)
            self.assertTrue(host._salvage_verify_timer.isActive())
            self.assertEqual(host._salvage_verify_timer.interval(), 5000)

            host._cancel_salvage_verification_timer(clear_pending=True)
            self.assertFalse(host._salvage_verify_timer.isActive())
            self.assertIsNone(host._salvage_verify_pending)

    def test_short_clip_eof_passes_with_recorded_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mpd = os.path.join(tmp, "session_salvage.mpd")
            Path(mpd).write_text("<MPD/>", encoding="utf-8")

            player = SimpleNamespace(
                idle_active=False, eof_reached=False, path=mpd, width=1920, height=1080,
                time_pos=2.1, duration=2.1,
            )
            host = _DummySalvageHost(tmp, player)
            host._reset_salvage_playback_evidence(tmp)
            host._salvage_verify_pending = os.path.normpath(tmp)
            host._record_salvage_playback_evidence(tmp)

            # Simulate a 2.1s clip finishing before the 5s window ends.
            player.idle_active = True
            player.eof_reached = True
            player.width = 0
            player.height = 0
            player.time_pos = 0.0

            ok, reason, log = host._investigate_salvage_playback(tmp)
            self.assertTrue(ok, f"Expected pass, got fail: {reason}\n{log}")
            self.assertEqual(reason, "")
            self.assertIn("VERDICT: PASS", log)
            self.assertIn("1920x1080", log)
            self.assertIn("borrowed library donor (healthy_clip)", log)
            self.assertIn("Video chunks: 12", log)

    def test_idle_clip_with_no_frames_fails_with_structured_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            mpd = os.path.join(tmp, "session_salvage.mpd")
            Path(mpd).write_text("<MPD/>", encoding="utf-8")

            player = SimpleNamespace(
                idle_active=True, eof_reached=False, path=mpd, width=0, height=0,
                time_pos=0.0, duration=0.0,
            )
            host = _DummySalvageHost(tmp, player)
            host._reset_salvage_playback_evidence(tmp)
            host._salvage_verify_pending = os.path.normpath(tmp)

            ok, reason, log = host._investigate_salvage_playback(tmp)
            self.assertFalse(ok)
            self.assertEqual(reason, "Playback is idle.")
            self.assertIn("VERDICT: FAIL", log)
            self.assertIn("Active media match: True", log)

    def test_dead_offer_dialog_uses_health_issue_icons_without_bullets(self) -> None:
        from PySide6.QtWidgets import QLabel

        from steempeg.ui.dead_clip_dialogs import DeadClipOfferDialog

        dlg = DeadClipOfferDialog(
            ["Video chunks present but no playable manifest"],
            parent=None,
        )
        try:
            labels = dlg.findChildren(QLabel)
            hint_labels = [lbl for lbl in labels if lbl.objectName() == "ErrorHint"]
            self.assertEqual(len(hint_labels), 1)
            self.assertEqual(
                hint_labels[0].text(), "Video chunks present but no playable manifest"
            )
            self.assertFalse(hint_labels[0].text().startswith("•"))
            icon_labels = [
                lbl for lbl in labels if lbl.property("health_issue_kind") == "critical"
            ]
            self.assertEqual(len(icon_labels), 1)
            self.assertEqual(icon_labels[0].width(), 16)
            self.assertFalse(icon_labels[0].pixmap().isNull())
        finally:
            dlg.deleteLater()

    def test_health_menu_issue_row_alignment_matches_header(self) -> None:
        from PySide6.QtWidgets import QLabel

        from steempeg.core.dash.health import ClipHealth, ClipHealthReport
        from steempeg.ui.player.clip_health_chrome import build_clip_health_menu

        report = ClipHealthReport(
            ClipHealth.DEAD, ["Video chunks present but no playable manifest"]
        )
        menu = build_clip_health_menu(None, report)
        try:
            actions = [a for a in menu.actions() if not a.isSeparator()]
            self.assertGreaterEqual(len(actions), 2)
            header_w = actions[0].defaultWidget()
            issue_w = actions[1].defaultWidget()
            self.assertEqual(issue_w.layout().spacing(), header_w.layout().spacing())
            self.assertEqual(issue_w.layout().spacing(), 8)
            icon_lbl = issue_w.findChildren(QLabel)[0]
            self.assertEqual(icon_lbl.width(), 16)
            self.assertEqual(icon_lbl.height(), 16)
            self.assertFalse(icon_lbl.pixmap().isNull())
        finally:
            menu.deleteLater()

    def test_build_netflix_grid_preserves_selection_border_across_rebuild(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem

        from steempeg.ui.library.clips_scan import LibraryClipsScanMixin

        class _FakeCard:
            def __init__(self, path: str) -> None:
                self.path = path
                self._selected = False

            def set_selected(self, selected: bool) -> None:
                self._selected = bool(selected)

        class _GridHost(LibraryClipsScanMixin):
            def __init__(self, path: str) -> None:
                self.ui = SimpleNamespace(table_clips=QTableWidget(1, 4))
                cell = QTableWidgetItem("Clip")
                cell.setData(Qt.ItemDataRole.UserRole, path)
                self.ui.table_clips.setItem(0, 0, cell)
                self.ui.table_clips.selectRow(0)
                self.grid_clips = QListWidget()
                self._library_panel_mode = "clips"
                self._preview_clip_path = path
                self._grid_select_in_progress = False
                self._clips_visual_selected_rows = set()
                self.cards: dict[str, _FakeCard] = {}
                self.grid_clips.itemSelectionChanged.connect(self._on_sel_changed)

            def _on_sel_changed(self) -> None:
                # Mimic real UI: clearing grid without blocker wipes table selection.
                if not self._grid_select_in_progress:
                    self.ui.table_clips.clearSelection()

            @staticmethod
            def _clip_key(path) -> str:
                return os.path.normcase(os.path.normpath(str(path))) if path else ""

            def _grid_item_clip_key(self, item) -> str:
                return self._clip_key(item.data(Qt.ItemDataRole.UserRole + 1))

            def _table_selected_clip_keys(self) -> set[str]:
                return {
                    self._clip_key(self.ui.table_clips.item(idx.row(), 0).data(Qt.ItemDataRole.UserRole))
                    for idx in self.ui.table_clips.selectionModel().selectedRows()
                }

            def _append_grid_card_for_row(self, row: int) -> None:
                p = self.ui.table_clips.item(row, 0).data(Qt.ItemDataRole.UserRole)
                it = QListWidgetItem()
                it.setData(Qt.ItemDataRole.UserRole + 1, p)
                self.grid_clips.addItem(it)
                self.cards[p] = _FakeCard(p)

            def _sync_clip_card_selection_visuals(self) -> None:
                keys = self._table_selected_clip_keys()
                for p, card in self.cards.items():
                    card.set_selected(self._clip_key(p) in keys)

        with tempfile.TemporaryDirectory() as tmp:
            host = _GridHost(tmp)
            host.build_netflix_grid()
            self.assertEqual(host.grid_clips.count(), 1)
            self.assertTrue(host.grid_clips.item(0).isSelected())
            self.assertEqual(host.ui.table_clips.selectionModel().selectedRows()[0].row(), 0)
            self.assertTrue(host.cards[tmp]._selected)

    def test_salvage_verified_entry_matches_windows_case_variant(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            norm = os.path.normpath(tmp)
            swapped = (
                norm[0].lower() + norm[1:]
                if norm[0].isupper()
                else norm[0].upper() + norm[1:]
            )
            host = _DummySalvageHost(tmp, None)
            host.cache_dir = tmp
            host._salvage_verified_cache = {
                swapped: {"mtime": os.path.getmtime(norm), "cured": True, "auto_play": True}
            }
            entry = host._salvage_verified_entry(norm)
            self.assertIsNotNone(entry)
            self.assertTrue(entry["cured"])
            self.assertTrue(entry["auto_play"])

    def test_title_bar_logo_lifts_only_during_festive_season(self) -> None:
        from unittest.mock import patch

        from PySide6.QtWidgets import QLabel

        from steempeg.ui.icon_utils import configure_title_bar_brand_logo

        lbl = QLabel()
        with patch("steempeg.ui.pro_appearance.is_festive_season", return_value=True):
            ok = configure_title_bar_brand_logo(lbl, bar_height=30)
            self.assertTrue(ok)
            self.assertEqual(lbl.width(), 20)
            self.assertGreater(lbl.contentsMargins().bottom(), 0)
            self.assertLessEqual(lbl.height(), 30)

        with patch("steempeg.ui.pro_appearance.is_festive_season", return_value=False):
            ok = configure_title_bar_brand_logo(lbl, bar_height=30)
            self.assertTrue(ok)
            self.assertEqual(lbl.width(), 16)
            self.assertEqual(lbl.height(), 16)
            m = lbl.contentsMargins()
            self.assertEqual((m.left(), m.top(), m.right(), m.bottom()), (0, 0, 0, 0))
        lbl.deleteLater()

    def test_verify_dialog_has_no_checkbox_and_cured_auto_plays(self) -> None:
        from steempeg.ui.widgets.steempeg_check import SteempegCheckBox

        dlg = DeadClipSalvageVerifyDialog()
        try:
            self.assertEqual(dlg.findChildren(SteempegCheckBox), [])
            self.assertTrue(dlg.always_play_salvage())
        finally:
            dlg.deleteLater()

        with tempfile.TemporaryDirectory() as tmp:
            host = _DummySalvageHost(tmp, None)
            host.cache_dir = tmp
            host._salvage_verified_cache = {
                os.path.normpath(tmp): {
                    "mtime": os.path.getmtime(tmp),
                    "cured": True,
                    "auto_play": False,
                }
            }
            self.assertTrue(host._is_salvage_auto_play(tmp))

    def test_apply_cured_status_updates_card_in_place_without_grid_rebuild(self) -> None:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QListWidget, QListWidgetItem, QTableWidget, QTableWidgetItem, QWidget

        from steempeg.core.dash import health
        from steempeg.ui.library.clips_constants import _CLIP_CURED_ROLE

        with tempfile.TemporaryDirectory() as tmp:
            table = QTableWidget(1, 4)
            t_item = QTableWidgetItem("Clip")
            t_item.setData(Qt.UserRole, tmp)
            table.setItem(0, 0, t_item)
            table.setItem(0, 3, QTableWidgetItem("5s"))

            grid = QListWidget()
            g_item = QListWidgetItem()
            g_item.setData(Qt.UserRole, 0)
            g_item.setData(Qt.UserRole + 1, tmp)
            grid.addItem(g_item)

            calls: dict[str, object] = {"health": None, "dead": None, "no_preview": None}

            class _CardWidget(QWidget):
                def set_health_color(self, color):
                    calls["health"] = color

                def set_unavailable(self, *, dead=None, no_preview=None):
                    calls["dead"] = dead
                    calls["no_preview"] = no_preview

                def has_thumbnail(self):
                    return True

            grid.setItemWidget(g_item, _CardWidget())

            class _CureHost(_DummySalvageHost):
                def __init__(self):
                    super().__init__(tmp, None)
                    self.ui = SimpleNamespace(table_clips=table)
                    self.grid_clips = grid
                    self.rebuilt = False
                    self.health_btn_updated = False
                    self.start_btn_synced = False

                def build_netflix_grid(self):
                    self.rebuilt = True

                def update_clip_health_button(self):
                    self.health_btn_updated = True

                def _sync_start_render_enabled(self):
                    self.start_btn_synced = True

            host = _CureHost()
            host._apply_cured_status_to_library_row(tmp)

            self.assertFalse(host.rebuilt)
            self.assertTrue(t_item.data(_CLIP_CURED_ROLE))
            self.assertEqual(calls["health"], health.HEALTH_COLORS[health.ClipHealth.CURED])
            self.assertIs(calls["dead"], False)
            self.assertIs(calls["no_preview"], False)
            self.assertTrue(host.health_btn_updated)
            self.assertTrue(host.start_btn_synced)

    def test_update_clip_health_button_shows_verification_badge(self) -> None:
        from PySide6.QtWidgets import QPushButton

        from steempeg.core.dash import health

        with tempfile.TemporaryDirectory() as tmp:
            btn = QPushButton()

            class _BadgeHost(_DummySalvageHost):
                def __init__(self):
                    super().__init__(tmp, None)
                    self.btn_clip_health = btn
                    self.ui = SimpleNamespace(table_clips=SimpleNamespace(currentRow=lambda: -1))
                    self._preview_clip_path = tmp

                def _active_rendered_preview_path(self):
                    return None

                def _current_header_clip_path(self):
                    return tmp

                def get_clip_display_health_report(self, _path):
                    return health.ClipHealthReport(health.ClipHealth.DEAD, ["No manifest"])

                def _is_clip_cured(self, _path):
                    return getattr(self, "_cured", False)

            host = _BadgeHost()
            host._salvage_verify_pending = os.path.normpath(tmp)
            host.update_clip_health_button()
            self.assertEqual(btn.text(), " Verification…")

            host._salvage_verify_pending = None
            host._salvage_verify_active_path = os.path.normpath(tmp)
            host.update_clip_health_button()
            self.assertEqual(btn.text(), " Verification…")

            host._salvage_verify_active_path = None
            host.update_clip_health_button()
            self.assertEqual(btn.text(), " Dead")

            btn.deleteLater()


if __name__ == "__main__":
    unittest.main()
