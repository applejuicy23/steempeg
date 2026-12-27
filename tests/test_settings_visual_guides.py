"""Regression tests for Settings minimalist preview guides and HiDPI header diagram."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

from steempeg.ui import ui_theme as ut
from steempeg.ui.settings_dialog import SettingsDialog
from steempeg.ui.widgets.header_layout_guide import HeaderLayoutDiagram
from steempeg.ui.widgets.icon_shape_guide import IconShapeCombo, IconShapeDiagram
from steempeg.ui.widgets.new_clip_corner_guide import NewClipCornerCombo, NewClipCornerDiagram
from steempeg.ui.widgets.setting_help import SettingHelpButton
from steempeg.ui.widgets.visual_settings_guides import (
    HoverQueueDiagram,
    ShellToolsDiagram,
    ThemePreviewCombo,
    ThemePreviewDiagram,
)


def _make_fake_app():
    return SimpleNamespace(
        _portable_shell=False,
        ui=None,
        load_user_settings=lambda: {},
        save_user_settings=lambda _data: True,
        apply_ui_theme=lambda *_a, **_kw: None,
    )


class HeaderLayoutDiagramHiDPITests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_draw_pixmap_and_icon_use_logical_size_for_hidpi_pixmaps(self):
        diagram = HeaderLayoutDiagram()
        self.addCleanup(diagram.deleteLater)
        # Simulate a 3x HiDPI 11x11 icon (33x33 physical pixels).
        pix = QPixmap(33, 33)
        pix.fill(QColor("#e05555"))
        pix.setDevicePixelRatio(3.0)

        self.assertEqual(diagram._logical_size(pix), (11.0, 11.0))

        drawn_targets: list[QRectF] = []

        class _FakePainter:
            def drawPixmap(self, target, _pix, _src):  # noqa: N802
                drawn_targets.append(QRectF(target))

        chip = QRectF(100.0, 10.0, 18.0, 20.0)
        diagram._icon(_FakePainter(), pix, chip)
        self.assertEqual(len(drawn_targets), 1)
        target = drawn_targets[0]
        self.assertAlmostEqual(target.width(), 11.0)
        self.assertAlmostEqual(target.height(), 11.0)
        self.assertAlmostEqual(target.center().x(), chip.center().x())
        self.assertAlmostEqual(target.center().y(), chip.center().y())
        self.assertTrue(chip.contains(target))

    def test_header_diagram_renders_all_sizes_and_layouts(self):
        diagram = HeaderLayoutDiagram()
        self.addCleanup(diagram.deleteLater)
        for layout in ("steam_like", "steempeg_ui"):
            for size in ("small", "medium", "large"):
                diagram.set_style(f"{size}|{layout}")
                pm = diagram.grab()
                self.assertFalse(pm.isNull())
                self.assertEqual(pm.width(), int(diagram.width() * pm.devicePixelRatio()))


class MinimalistGuidesRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_new_clip_corner_diagram_renders_all_corners(self):
        diagram = NewClipCornerDiagram()
        self.addCleanup(diagram.deleteLater)
        for corner in ("top_left", "top_right", "bottom_left", "bottom_right"):
            diagram.set_style(corner)
            self.assertFalse(diagram.grab().isNull())

    def test_icon_shape_diagram_renders_all_shapes(self):
        diagram = IconShapeDiagram()
        self.addCleanup(diagram.deleteLater)
        diagram._ensure_assets()
        self.assertIsNotNone(diagram._playinfo)
        self.assertFalse(diagram._playinfo.isNull())
        for shape in ("square", "soft", "circle"):
            diagram.set_style(shape)
            self.assertFalse(diagram.grab().isNull())

    def test_real_bundled_guide_assets_load(self):
        from steempeg.ui.widgets.visual_settings_guides import _ensure_assets

        assets = _ensure_assets()
        for key in (
            "logo",
            "info_white",
            "settings_white",
            "update_white",
            "dev_white",
            "info_color",
            "update_color",
            "settings_color",
            "playinfo",
        ):
            pix = assets[key]
            self.assertIsNotNone(pix, f"missing asset {key}")
            self.assertFalse(pix.isNull(), f"null pixmap for asset {key}")

    def test_hover_queue_diagram_timer_and_render(self):
        diagram = HoverQueueDiagram()
        self.addCleanup(diagram.deleteLater)
        diagram.set_style("on|library_left")
        self.assertFalse(diagram._timer.isActive())
        diagram.show()
        self.assertTrue(diagram._timer.isActive())
        diagram._phase = 0.65
        self.assertFalse(diagram.grab().isNull())
        diagram.set_style("on|queue_left")
        self.assertFalse(diagram.grab().isNull())
        diagram.set_style("off|library_left")
        self.assertFalse(diagram._timer.isActive())
        self.assertFalse(diagram.grab().isNull())
        diagram.set_style("off|queue_left")
        self.assertFalse(diagram.grab().isNull())
        diagram.hide()
        self.assertFalse(diagram._timer.isActive())

    def test_shell_tools_diagram_renders_on_and_off(self):
        diagram = ShellToolsDiagram()
        self.addCleanup(diagram.deleteLater)
        diagram.set_style("off")
        off_h = diagram.height()
        self.assertFalse(diagram.grab().isNull())
        diagram.set_style("on")
        on_h = diagram.height()
        self.assertLess(on_h, off_h)
        self.assertFalse(diagram.grab().isNull())

    def test_theme_preview_diagram_renders_all_themes(self):
        diagram = ThemePreviewDiagram()
        self.addCleanup(diagram.deleteLater)
        for theme in (ut.UI_THEME_TRUE_DARK, ut.UI_THEME_DEFAULT, ut.UI_THEME_TRUE_DARK_OLED):
            diagram.set_style(theme)
            self.assertFalse(diagram.grab().isNull())


class SettingsDialogGuidesIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def _build_dialog(self, settings: dict | None = None) -> SettingsDialog:
        prev_theme = ut.get_ui_theme()
        ut.apply_palette(ut.UI_THEME_TRUE_DARK)
        self.addCleanup(ut.apply_palette, prev_theme)
        host = QWidget()
        self.addCleanup(host.deleteLater)
        app = _make_fake_app()
        dlg = SettingsDialog(app, parent=host, prepared_settings=settings or {})
        dlg.finish_preparation()
        self.addCleanup(dlg.deleteLater)
        return dlg

    def test_settings_dialog_wires_all_new_guides_and_labels(self):
        dlg = self._build_dialog()
        self.assertIsInstance(dlg._combo_new_clip_corner, NewClipCornerCombo)
        self.assertIsInstance(dlg._combo_icon_shape, IconShapeCombo)
        self.assertIsInstance(dlg._combo_ui_theme, ThemePreviewCombo)

        self.assertIsInstance(dlg._new_clip_corner_hint, SettingHelpButton)
        self.assertEqual(dlg._new_clip_corner_hint._diagram_kind, "new_clip_corner")
        self.assertTrue(dlg._new_clip_corner_hint.property("help_placed"))

        self.assertIsInstance(dlg._icon_shape_hint, SettingHelpButton)
        self.assertEqual(dlg._icon_shape_hint._diagram_kind, "icon_shape")
        self.assertTrue(dlg._icon_shape_hint.property("help_placed"))

        self.assertIsInstance(dlg._ui_theme_hint, SettingHelpButton)
        self.assertEqual(dlg._ui_theme_hint._diagram_kind, "ui_theme")

        self.assertIsInstance(dlg._queue_hover_hint, SettingHelpButton)
        self.assertEqual(dlg._queue_hover_hint._diagram_kind, "queue_hover")

        self.assertIsInstance(dlg._shell_tools_hint, SettingHelpButton)
        self.assertEqual(dlg._shell_tools_hint._diagram_kind, "shell_tools_title")

        corner_labels = [
            lbl for lbl in dlg.findChildren(QLabel) if lbl.text() == "New clip card corner"
        ]
        self.assertEqual(len(corner_labels), 1)
        self.assertIn("font-size: 11px", corner_labels[0].styleSheet())

        # Ensure every new SettingHelpButton builds its splash card cleanly.
        for btn in (
            dlg._new_clip_corner_hint,
            dlg._icon_shape_hint,
            dlg._ui_theme_hint,
            dlg._queue_hover_hint,
            dlg._shell_tools_hint,
        ):
            splash = btn._ensure_splash()
            splash.set_content(btn._help_title, btn._text)
            self.assertGreater(splash.width(), 120)
            self.assertGreater(splash.height(), 60)

    def test_settings_only_theme_hover_preview_keeps_global_theme_and_restores(self):
        dlg = self._build_dialog({ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK})
        self.assertEqual(ut.get_ui_theme(), ut.UI_THEME_TRUE_DARK)

        oled = ut.palette_for(ut.UI_THEME_TRUE_DARK_OLED)
        dlg._preview_settings_window_theme(ut.UI_THEME_TRUE_DARK_OLED)
        self.assertEqual(ut.get_ui_theme(), ut.UI_THEME_TRUE_DARK)
        self.assertEqual(dlg._card._bar_fill.name(), oled.chrome_title_bar)
        self.assertEqual(dlg._card._body_fill.name(), oled.chrome_app_bg)

        default_pal = ut.palette_for(ut.UI_THEME_DEFAULT)
        dlg._preview_settings_window_theme(ut.UI_THEME_DEFAULT)
        self.assertEqual(ut.get_ui_theme(), ut.UI_THEME_TRUE_DARK)
        self.assertEqual(dlg._card._bar_fill.name(), default_pal.chrome_title_bar)
        self.assertEqual(dlg._card._body_fill.name(), default_pal.chrome_app_bg)

        with patch.object(dlg._app, "refresh_game_icon_shapes", create=True):
            dlg.reject()
        committed = ut.palette_for(ut.UI_THEME_TRUE_DARK)
        self.assertEqual(ut.get_ui_theme(), ut.UI_THEME_TRUE_DARK)
        self.assertEqual(dlg._card._bar_fill.name(), committed.chrome_title_bar)
        self.assertEqual(dlg._card._body_fill.name(), committed.chrome_app_bg)
        self.assertIsNone(dlg._settings_preview_theme)

    def test_tab_switch_and_reject_on_visual_do_not_trigger_theme_preview(self):
        dlg = self._build_dialog({ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK})
        dlg.show()
        self.qt.processEvents()
        tabs = dlg._settings_tabs
        visual_idx = next(
            i for i, (title, _p, _l) in enumerate(dlg._settings_pages) if title == "Visual"
        )
        tabs.setCurrentIndex(visual_idx)
        self.qt.processEvents()

        with patch.object(
            dlg, "_preview_settings_window_theme", wraps=dlg._preview_settings_window_theme
        ) as preview_spy:
            tabs.setCurrentIndex(0)
            self.qt.processEvents()
            preview_spy.assert_not_called()
            self.assertIsNone(dlg._settings_preview_theme)

            tabs.setCurrentIndex(visual_idx)
            self.qt.processEvents()
            dlg.reject()
            preview_spy.assert_not_called()
            self.assertIsNone(dlg._settings_preview_theme)

    def test_theme_combo_open_close_without_change_is_noop_and_hover_restore_clears(self):
        dlg = self._build_dialog({ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK})
        dlg.show()
        self.qt.processEvents()
        visual_idx = next(
            i for i, (title, _p, _l) in enumerate(dlg._settings_pages) if title == "Visual"
        )
        dlg._settings_tabs.setCurrentIndex(visual_idx)
        self.qt.processEvents()

        combo = dlg._combo_ui_theme
        with patch.object(
            dlg, "_apply_preview_theme_chrome", wraps=dlg._apply_preview_theme_chrome
        ) as apply_spy:
            combo.showPopup()
            combo.hidePopup()
            self.assertEqual(apply_spy.call_count, 0)
            self.assertIsNone(dlg._settings_preview_theme)

            combo.showPopup()
            dlg._preview_settings_window_theme(ut.UI_THEME_DEFAULT, skip_open_theme_combo=True)
            self.assertEqual(dlg._settings_preview_theme, ut.UI_THEME_DEFAULT)
            self.assertEqual(apply_spy.call_count, 1)

            combo.hidePopup()
            self.assertIsNone(dlg._settings_preview_theme)
            self.assertEqual(apply_spy.call_count, 2)
            self.assertEqual(dlg._settings_preview_styled_pages, set())
            self.assertFalse(dlg._settings_preview_combo_stale)

    def test_warmup_retain_take_reject_keeps_preview_theme_clean(self):
        from steempeg.ui.settings_dialog import _SettingsWarmup

        prev_theme = ut.get_ui_theme()
        ut.apply_palette(ut.UI_THEME_TRUE_DARK)
        self.addCleanup(ut.apply_palette, prev_theme)
        host = QWidget()
        self.addCleanup(host.deleteLater)
        app = _make_fake_app()
        app.ui = host
        app.load_user_settings = lambda: {ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK}
        warmup = _SettingsWarmup(app)
        dlg = warmup.build_for_opening()
        self.addCleanup(dlg.deleteLater)
        self.assertTrue(warmup.retain(dlg))

        reopened = warmup.take()
        self.assertIs(reopened, dlg)
        self.assertIsNone(reopened._settings_preview_theme)
        visual_idx = next(
            i for i, (title, _p, _l) in enumerate(reopened._settings_pages) if title == "Visual"
        )
        reopened._settings_tabs.setCurrentIndex(visual_idx)
        reopened.reject()
        self.assertIsNone(reopened._settings_preview_theme)

    def test_hover_queue_and_theme_diagrams_reuse_cached_pixmaps(self):
        hq = HoverQueueDiagram()
        self.addCleanup(hq.deleteLater)
        hq.set_style("on|library_left")
        hq.grab()
        first_hq = hq._bg_cache
        self.assertIsNotNone(first_hq)
        hq._phase = 0.65
        hq.grab()
        self.assertIs(hq._bg_cache, first_hq)
        hq.set_style("off|queue_left")
        hq.grab()
        self.assertIsNot(hq._bg_cache, first_hq)

        td = ThemePreviewDiagram()
        self.addCleanup(td.deleteLater)
        td.set_style(ut.UI_THEME_TRUE_DARK)
        td.grab()
        first_td = td._bg_cache
        self.assertIsNotNone(first_td)
        td.grab()
        self.assertIs(td._bg_cache, first_td)
        td.set_style(ut.UI_THEME_DEFAULT)
        td.grab()
        self.assertIsNot(td._bg_cache, first_td)

    def test_scroll_inner_background_matches_active_and_preview_themes(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QScrollArea

        dlg = self._build_dialog({ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK})
        dlg.show()
        self.qt.processEvents()
        td_bg = ut.palette_for(ut.UI_THEME_TRUE_DARK).chrome_app_bg
        tabs = dlg._settings_tabs
        for i in range(tabs.count()):
            scroll = tabs.widget(i)
            self.assertIsInstance(scroll, QScrollArea)
            inner = scroll.widget()
            self.assertTrue(inner.testAttribute(Qt.WidgetAttribute.WA_StyledBackground))
            self.assertIn(
                f"QWidget#settingsPageInner {{ background-color: {td_bg}; }}",
                scroll.styleSheet(),
            )

        # Grab pixel from inner scroll body on General tab (outside section cards).
        gen_scroll = tabs.widget(0)
        pm = gen_scroll.widget().grab()
        self.assertEqual(pm.toImage().pixelColor(2, 2).name(), td_bg)

        visual_idx = next(
            i for i, (title, _p, _l) in enumerate(dlg._settings_pages) if title == "Visual"
        )
        tabs.setCurrentIndex(visual_idx)
        self.qt.processEvents()
        vis_scroll = tabs.widget(visual_idx)

        for target in (ut.UI_THEME_DEFAULT, ut.UI_THEME_TRUE_DARK_OLED):
            expected_bg = ut.palette_for(target).chrome_app_bg
            dlg._preview_settings_window_theme(target)
            self.assertIn(
                f"QWidget#settingsPageInner {{ background-color: {expected_bg}; }}",
                vis_scroll.styleSheet(),
            )
            self.assertEqual(vis_scroll.widget().grab().toImage().pixelColor(2, 2).name(),
                             expected_bg)

        with patch.object(dlg._app, "refresh_game_icon_shapes", create=True):
            dlg.reject()
        self.assertIn(
            f"QWidget#settingsPageInner {{ background-color: {td_bg}; }}",
            vis_scroll.styleSheet(),
        )

    def test_warmup_ignores_mouse_move_and_batches_slices(self):
        import time
        from PySide6.QtCore import QEvent
        from steempeg.ui.settings_dialog import _SettingsWarmup

        self.assertNotIn(QEvent.Type.MouseMove, _SettingsWarmup._INPUT_EVENTS)
        prev_theme = ut.get_ui_theme()
        ut.apply_palette(ut.UI_THEME_TRUE_DARK)
        self.addCleanup(ut.apply_palette, prev_theme)
        host = QWidget()
        host.show()
        self.addCleanup(host.deleteLater)
        app = _make_fake_app()
        app.ui = host
        app.load_user_settings = lambda: {ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK}
        warmup = _SettingsWarmup(app)
        self.addCleanup(warmup._stop)
        self.addCleanup(warmup._discard)
        warmup.last_input = 0.0
        # Force one step via _step() and verify multiple slices ran in a single tick.
        calls = 0
        warmup.dialog = warmup.build_for_opening()
        warmup.dialog.deleteLater()
        warmup.dialog = None
        orig_init = SettingsDialog.__init__

        def _wrapped_init(self_dlg, *args, **kwargs):
            orig_init(self_dlg, *args, **kwargs)
            orig_next = self_dlg.prepare_next_step

            def _counting_next():
                nonlocal calls
                calls += 1
                return orig_next()

            self_dlg.prepare_next_step = _counting_next

        with patch.object(SettingsDialog, "__init__", _wrapped_init):
            warmup._step()
        self.assertGreaterEqual(calls, 1)
        if warmup.dialog is not None:
            prev_calls = calls
            warmup.last_input = time.monotonic() - 1.0
            warmup._step()
            self.assertGreaterEqual(calls - prev_calls, 2)

    def test_warmup_runs_while_background_workers_active_and_warms_rail_svgs(self):
        from steempeg.ui import settings_layouts as sl
        from steempeg.ui.settings_dialog import _SettingsWarmup

        prev_theme = ut.get_ui_theme()
        ut.apply_palette(ut.UI_THEME_TRUE_DARK)
        self.addCleanup(ut.apply_palette, prev_theme)
        host = QWidget()
        host.show()
        self.addCleanup(host.deleteLater)
        app = _make_fake_app()
        app.ui = host
        app.load_user_settings = lambda: {ut.KEY_UI_THEME: ut.UI_THEME_TRUE_DARK}
        app._startup_measurement = SimpleNamespace(result=None)
        app._progressive_clips_worker = object()
        app._screenshots_prefetch_worker = object()
        app._history_preload_running = True
        app._startup_settle_active = True

        warmup = _SettingsWarmup(app)
        self.addCleanup(warmup._stop)
        self.addCleanup(warmup._discard)
        # Still defers while startup settle veil is active.
        warmup._step()
        self.assertIsNone(warmup.dialog)

        # Runs immediately once settle clears, even with background workers active.
        app._startup_settle_active = False
        warmup._step()
        self.assertIsNotNone(warmup.dialog)

        sl._STROKE_ICON_CACHE.clear()
        sl.warm_rail_glyph_cache()
        idle = ut.active_palette().neo_nav_idle
        for title, filename in sl._RAIL_GLYPHS.items():
            color = sl._PRO_STAR if title == "PRO" else idle
            self.assertIn((filename, color, sl._RAIL_ICON_PX), sl._STROKE_ICON_CACHE)
        self.assertIn(
            (sl._RAIL_GLYPHS["General"], "#ffffff", sl._RAIL_ICON_PX),
            sl._STROKE_ICON_CACHE,
        )


if __name__ == "__main__":
    unittest.main()
