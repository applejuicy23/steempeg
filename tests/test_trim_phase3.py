"""Automated tests for Steempeg v62 Phase 3 (Trim Advanced UI & adaptive footer)."""
from __future__ import annotations

import os
import unittest

from steempeg.core.trim_model import (
    TrimModel,
    format_trim_ms,
    parse_trim_ms,
)


class TrimTimecodeAndSlotTests(unittest.TestCase):
    """Pure-Python tests for ms timecode formatting/parsing and free-slot lookup."""

    def test_format_and_parse_millisecond_precision(self) -> None:
        self.assertEqual(format_trim_ms(0), "00:00.000")
        self.assertEqual(format_trim_ms(5_432), "00:05.432")
        self.assertEqual(format_trim_ms(3_661_789), "01:01:01.789")
        self.assertEqual(format_trim_ms(12_345, force_hours=True), "00:00:12.345")

        self.assertEqual(parse_trim_ms("00:05.432"), 5_432)
        self.assertEqual(parse_trim_ms("01:02:03.450"), 3_723_450)
        self.assertEqual(parse_trim_ms("12.345"), 12_345)
        self.assertEqual(parse_trim_ms("12,345"), 12_345)
        self.assertEqual(parse_trim_ms("750ms"), 750)
        self.assertEqual(parse_trim_ms("90"), 90_000)

        for bad in ("", "   ", "-1:00", "00:60.000", "01:65:00", "abc", "1:2:3:4", "nan"):
            self.assertIsNone(parse_trim_ms(bad), f"Expected None for {bad!r}")

    def test_free_gaps_and_find_free_slot(self) -> None:
        model = TrimModel(duration_ms=30_000, min_segment_ms=500)
        self.assertEqual(model.free_gaps(), ((0, 30_000),))
        self.assertEqual(model.find_free_slot(15_000, preferred_length_ms=4_000), (13_000, 17_000))

        model.add_segment(2_000, 10_000)
        model.add_segment(18_000, 25_000)
        self.assertEqual(model.free_gaps(), ((0, 2_000), (10_000, 18_000), (25_000, 30_000)))
        self.assertEqual(model.find_free_slot(14_000, preferred_length_ms=4_000), (12_000, 16_000))
        # Playhead inside an existing segment selects the nearest free gap boundary.
        self.assertEqual(model.find_free_slot(9_000, preferred_length_ms=3_000), (10_000, 13_000))


class QtPhase3Tests(unittest.TestCase):
    """Offscreen Qt tests for TrimAdvancedDialog, two-way sync, and footer portal."""

    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication

        cls._app = QApplication.instance() or QApplication([])

    @staticmethod
    def _flush() -> None:
        from PySide6.QtWidgets import QApplication

        QApplication.processEvents()

    def _build_dialog(self, duration_ms: int = 30_000):
        from steempeg.ui.player.controls.timeline import TimelineCanvas
        from steempeg.ui.trim_advanced_dialog import TrimAdvancedDialog

        canvas = TimelineCanvas()
        canvas.set_duration(duration_ms)
        canvas.resize(800, 68)
        canvas.show()
        seeks: list[float] = []
        playhead = {"ms": 12_000.0}
        dlg = TrimAdvancedDialog(
            canvas.trim_controller,
            get_playhead_ms=lambda: playhead["ms"],
            seek_to_ms=lambda ms: seeks.append(float(ms)),
        )
        dlg.show()
        self._flush()
        return canvas, dlg, playhead, seeks

    def test_dialog_is_non_modal_and_syncs_both_ways_with_focus_preservation(self) -> None:
        from PySide6.QtCore import Qt

        canvas, dlg, playhead, _seeks = self._build_dialog()
        try:
            self.assertFalse(dlg.isModal())
            self.assertEqual(dlg.windowModality(), Qt.WindowModality.NonModal)
            self.assertEqual(dlg._right_stack.currentIndex(), 0)

            # TA -> Timeline: create first segment from empty state.
            dlg._btn_create_empty.click()
            self._flush()
            self.assertTrue(canvas.is_trim_mode)
            self.assertEqual(len(canvas.trim_controller.segments), 1)
            self.assertEqual(dlg._table.rowCount(), 1)
            self.assertEqual(dlg._right_stack.currentIndex(), 1)

            seg1 = canvas.trim_controller.segments[0]
            # TA -> Timeline: edit start with millisecond precision.
            dlg._start_edit.setFocus()
            dlg._start_edit.setText("00:08.125")
            dlg._start_edit.textEdited.emit("00:08.125")
            dlg._start_edit.returnPressed.emit()
            self._flush()
            self.assertEqual(canvas.trim_controller.get_segment(seg1.id).start_ms, 8_125)

            # Add second segment via TA Add button, then select seg1 in TA.
            playhead["ms"] = 25_000.0
            dlg._btn_add.click()
            self._flush()
            self.assertEqual(len(canvas.trim_controller.segments), 2)
            seg2 = canvas.trim_controller.segments[1]
            self.assertEqual(canvas.trim_controller.active_segment_id, seg2.id)

            dlg._table.selectRow(0)
            self._flush()
            self.assertEqual(canvas.trim_controller.active_segment_id, seg1.id)

            # Neighbor clamping in TA -> Timeline prevents overlapping seg2.
            dlg._end_edit.setText("00:29.000")
            dlg._end_edit.textEdited.emit("00:29.000")
            dlg._end_edit.returnPressed.emit()
            self._flush()
            self.assertLessEqual(
                canvas.trim_controller.get_segment(seg1.id).end_ms,
                canvas.trim_controller.get_segment(seg2.id).start_ms,
            )
            self.assertTrue(bool(dlg._lbl_validation.text()))

            # Invalid input shows error and reverts on focus-out.
            dlg._start_edit.setText("not-a-time")
            dlg._start_edit.textEdited.emit("not-a-time")
            dlg._start_edit.returnPressed.emit()
            self._flush()
            self.assertTrue(bool(dlg._lbl_validation.text()))
            dlg._start_edit.editingFinished.emit()
            self._flush()
            self.assertEqual(
                dlg._start_edit.text(),
                format_trim_ms(canvas.trim_controller.get_segment(seg1.id).start_ms),
            )

            # Timeline -> TA incremental drag updates without rebuilding table rows
            # and without overwriting an in-progress dirty field with focus.
            rebuilds_before = dlg._table_rebuild_count
            dlg._start_edit.setFocus()
            self._flush()
            dlg._start_edit.setText("00:09.5")
            dlg._start_edit.textEdited.emit("00:09.5")

            canvas.trim_controller.begin_edit()
            canvas.trim_controller.update_segment(seg1.id, end_ms=17_250, clamp=True)
            self._flush()
            self.assertEqual(dlg._table_rebuild_count, rebuilds_before)
            self.assertEqual(dlg._table.item(0, 2).text(), "00:17.250")
            if dlg._start_edit.hasFocus():
                self.assertEqual(dlg._start_edit.text(), "00:09.5")
            self.assertEqual(dlg._end_edit.text(), "00:17.250")
            canvas.trim_controller.commit_edit()
            self._flush()

            # Escape reverts unfinished edit without closing TA dialog.
            dlg._start_edit.escape_pressed.emit()
            self._flush()
            self.assertTrue(dlg.isVisible())
            self.assertEqual(
                dlg._start_edit.text(),
                format_trim_ms(canvas.trim_controller.get_segment(seg1.id).start_ms),
            )
        finally:
            dlg.close()
            canvas.close()

    def test_split_remove_undo_redo_and_hotkey_routing(self) -> None:
        from PySide6.QtCore import QEvent, Qt
        from PySide6.QtGui import QKeyEvent
        from PySide6.QtWidgets import QApplication

        from steempeg.ui.player.fullscreen import FullscreenEventFilter

        canvas, dlg, playhead, _seeks = self._build_dialog(40_000)
        try:
            canvas.trim_controller.add_segment(2_000, 20_000)
            self._flush()
            playhead["ms"] = 10_000.0
            dlg._btn_split.click()
            self._flush()
            self.assertEqual(len(canvas.trim_controller.segments), 2)
            self.assertEqual(dlg._table.rowCount(), 2)

            # Undo via button restores 1 segment.
            dlg._btn_undo.click()
            self._flush()
            self.assertEqual(len(canvas.trim_controller.segments), 1)

            # Redo via FullscreenEventFilter while TA window is active and focus is NOT a line edit.
            dummy_app = type(
                "_App",
                (),
                {
                    "_is_closing": False,
                    "ui": None,
                    "player_footer_frame": None,
                    "_trim_advanced_dlg": dlg,
                    "undo_trim": lambda _s=None: canvas.trim_controller.undo(),
                    "redo_trim": lambda _s=None: canvas.trim_controller.redo(),
                },
            )()
            filt = FullscreenEventFilter(dummy_app)
            dlg.activateWindow()
            dlg._table.setFocus()
            self._flush()
            if QApplication.activeWindow() is dlg and not dlg._start_edit.hasFocus():
                redo_ev = QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_Y,
                    Qt.KeyboardModifier.ControlModifier,
                )
                self.assertTrue(filt.eventFilter(dlg, redo_ev))
                self.assertEqual(len(canvas.trim_controller.segments), 2)

            # While QLineEdit inside TA has focus, FullscreenEventFilter must NOT steal Ctrl+Z.
            dlg._start_edit.setFocus()
            self._flush()
            if dlg._start_edit.hasFocus():
                undo_ev = QKeyEvent(
                    QEvent.Type.KeyPress,
                    Qt.Key.Key_Z,
                    Qt.KeyboardModifier.ControlModifier,
                )
                self.assertFalse(filt.eventFilter(dlg._start_edit, undo_ev))

            # Clear all disables trim and switches to empty view; Undo restores it.
            dlg._btn_clear_all.click()
            self._flush()
            self.assertFalse(canvas.is_trim_mode)
            self.assertEqual(dlg._right_stack.currentIndex(), 0)
            dlg._btn_undo.click()
            self._flush()
            self.assertTrue(canvas.is_trim_mode)

            # Removing last segment cleans up safely; closing disconnects signals.
            dlg.close()
            self._flush()
            self.assertFalse(dlg._signals_connected)
            canvas.trim_controller.add_segment(22_000, 26_000)
            canvas.trim_controller.set_duration(28_000)
        finally:
            canvas.close()

    def _build_footer_harness(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QFrame,
            QHBoxLayout,
            QLabel,
            QPushButton,
            QSizePolicy,
            QVBoxLayout,
            QWidget,
        )

        from steempeg.ui.interface_scale import InterfaceScale
        from steempeg.ui.player.controls.adaptive_trim_tools import (
            sync_trim_advanced_button_style,
            sync_trim_tools_placement,
        )
        from steempeg.ui.player.controls.center_pinned_row import CenterPinnedRow
        from steempeg.ui.player.controls.timeline import TimelineCanvas

        host = QWidget()
        host_lay = QVBoxLayout(host)
        host_lay.setContentsMargins(0, 0, 0, 0)

        footer = QFrame(host)
        footer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)
        v_lay = QVBoxLayout(footer)
        v_lay.setContentsMargins(15, 12, 15, 12)
        v_lay.setSpacing(5)

        left_wrap = QWidget(footer)
        lw = QHBoxLayout(left_wrap)
        lw.setContentsMargins(0, 0, 0, 0)
        lw.setSpacing(10)
        vol = QWidget(footer)
        vol.setFixedSize(44, 40)
        vol.btn_icon = QPushButton(vol)  # type: ignore[attr-defined]
        vol.btn_icon.setFixedSize(40, 40)
        vol.btn_icon.move(0, 0)
        speed = QWidget(footer)
        speed.setFixedSize(44, 40)
        lw.addWidget(vol)
        lw.addWidget(speed)
        lw.addStretch(1)

        label_time = QLabel("00:10 / 00:30", footer)
        label_time.setMinimumWidth(170)

        right_wrap = QWidget(footer)
        rw = QHBoxLayout(right_wrap)
        rw.setContentsMargins(0, 0, 0, 0)
        rw.setSpacing(10)

        marker_pill = QFrame(footer)
        mp_lay = QHBoxLayout(marker_pill)
        mp_lay.setContentsMargins(5, 0, 5, 0)
        mp_lay.setSpacing(4)
        btn_add_m = QPushButton()
        btn_add_m.setFixedSize(40, 40)
        btn_ms = QPushButton()
        btn_ms.setFixedSize(40, 40)
        mp_lay.addWidget(btn_add_m)
        mp_lay.addWidget(btn_ms)

        btn_shot = QPushButton("S", footer)
        btn_shot.setFixedSize(40, 40)

        tools_pill = QFrame(footer)
        tp_lay = QHBoxLayout(tools_pill)
        tp_lay.setContentsMargins(5, 0, 5, 0)
        tp_lay.setSpacing(4)
        cut1 = QPushButton("1")
        cut2 = QPushButton("2")
        cutb = QPushButton("R")
        btn_ta = QPushButton("TA")
        for b in (cut1, cut2, cutb, btn_ta):
            b.setFixedSize(40, 40)
            tp_lay.addWidget(b)
        tools_pill.hide()

        btn_trim = QPushButton(" Trim", footer)
        btn_trim.setFixedSize(96, 30)

        pill_container = QFrame(footer)
        pc_lay = QHBoxLayout(pill_container)
        pc_lay.setContentsMargins(5, 0, 5, 0)
        pc_lay.setSpacing(4)
        b_th = QPushButton()
        b_th.setFixedSize(40, 40)
        b_fs = QPushButton()
        b_fs.setFixedSize(40, 40)
        pc_lay.addWidget(b_th)
        pc_lay.addWidget(b_fs)

        rw.addStretch(1)
        rw.addWidget(marker_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        rw.addWidget(btn_shot, 0, Qt.AlignmentFlag.AlignVCenter)
        rw.addWidget(tools_pill, 0, Qt.AlignmentFlag.AlignVCenter)
        rw.addWidget(btn_trim, 0, Qt.AlignmentFlag.AlignVCenter)
        rw.addWidget(pill_container, 0, Qt.AlignmentFlag.AlignVCenter)

        row = CenterPinnedRow(left_wrap, label_time, right_wrap, footer)
        v_lay.addWidget(row)

        transport = QHBoxLayout()
        play_btn = QPushButton("Play", footer)
        play_btn.setFixedSize(48, 48)
        transport.addStretch(1)
        transport.addWidget(play_btn)
        transport.addStretch(1)
        v_lay.addLayout(transport)
        host_lay.addWidget(footer)

        canvas = TimelineCanvas()
        canvas.set_duration(30_000)

        scale_box = {"val": InterfaceScale(100, 100)}
        tl_holder = type("_TL", (), {"canvas": canvas, "is_trim_mode": False})()
        app_obj = type(
            "_FooterApp",
            (),
            {
                "ui": host,
                "player_footer_frame": footer,
                "_footer_controls_row": row,
                "volume_control": vol,
                "speed_control": speed,
                "marker_pill": marker_pill,
                "btn_add_marker": btn_add_m,
                "btn_marker_settings": btn_ms,
                "btn_screenshot": btn_shot,
                "trim_tools_pill": tools_pill,
                "btn_clipcut1": cut1,
                "btn_clipcut2": cut2,
                "btn_clipcutback": cutb,
                "btn_trim_advanced": btn_ta,
                "btn_trim": btn_trim,
                "pill_container": pill_container,
                "custom_timeline": tl_holder,
                "_trim_advanced_placement": "pill",
                "_screenshot_placement": "inline",
                "_footer_interface_scale": lambda _s=None: scale_box["val"],
            },
        )()

        def _set_trim(active: bool, *, animate: bool = False) -> None:
            canvas._trim_mode = active
            tl_holder.is_trim_mode = active
            btn_trim.setText(" Cancel" if active else " Trim")
            sync_trim_tools_placement(app_obj, animate=animate)
            self._flush()

        def _set_width(width: int, *, scale_pct: int = 100) -> None:
            sc = InterfaceScale(scale_pct, 100)
            scale_box["val"] = sc
            row.set_interface_scale(sc)
            chip = sc.pixels(40)
            for b in (vol.btn_icon, btn_shot, cut1, cut2, cutb, btn_ta, btn_add_m, btn_ms):
                b.setFixedSize(chip, chip)
            vol.setFixedSize(sc.pixels(44), chip)
            speed.setFixedSize(sc.pixels(44), chip)
            sync_trim_advanced_button_style(app_obj)
            host.resize(width, 200)
            self._flush()
            sync_trim_tools_placement(app_obj, animate=False)
            self._flush()

        host.resize(1500, 200)
        host.show()
        self._flush()
        sync_trim_tools_placement(app_obj, animate=False)
        self._flush()
        return app_obj, host, _set_trim, _set_width

    def test_wide_vs_compressed_portal_scaling_and_cancellation(self) -> None:
        from steempeg.ui.player.controls.adaptive_trim_tools import sync_trim_tools_placement
        from steempeg.ui.player.controls.footer_pill_anim import cancel_portal_anim

        app_obj, host, set_trim, set_width = self._build_footer_harness()
        try:
            shots: list[str] = []
            app_obj.btn_screenshot.clicked.connect(lambda: shots.append("snap"))

            # 1. Wide + Trim ON: screenshot stays inline, TA lives inside trim_tools_pill.
            set_width(1500)
            set_trim(True, animate=False)
            self.assertEqual(app_obj._trim_tools_placement, "left")
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")
            self.assertIs(app_obj.btn_trim_advanced.parentWidget(), app_obj.trim_tools_pill)
            self.assertTrue(app_obj.btn_trim_advanced.isVisible())
            self.assertTrue(app_obj.btn_screenshot.isVisible())

            # 2. Compressed + Trim ON (<= 1280): screenshot portals under volume; TA moves to rail.
            set_width(1100)
            self.assertEqual(app_obj._trim_tools_placement, "below")
            self.assertEqual(app_obj._screenshot_placement, "portal_left")
            self.assertEqual(app_obj._trim_advanced_placement, "rail")
            self.assertIs(app_obj.btn_screenshot.parentWidget(), app_obj.player_footer_frame)
            self.assertIsNot(app_obj.btn_trim_advanced.parentWidget(), app_obj.trim_tools_pill)
            self.assertTrue(app_obj.btn_screenshot.isVisible())
            self.assertTrue(app_obj.btn_trim_advanced.isVisible())
            # Screenshot must sit below volume_control without overlapping it.
            vol_rect = app_obj.volume_control.geometry()
            row_offset = app_obj._footer_controls_row.y()
            vol_bottom = row_offset + vol_rect.bottom()
            self.assertGreaterEqual(app_obj.btn_screenshot.y(), vol_bottom + 2)
            # Single real button remains clickable.
            app_obj.btn_screenshot.click()
            self.assertEqual(len(shots), 1)

            # 3. Live scale change (125%, 150%) while portaled preserves non-overlap and size.
            set_width(1100, scale_pct=125)
            self.assertEqual(app_obj.btn_screenshot.width(), 50)
            set_width(1100, scale_pct=150)
            self.assertEqual(app_obj.btn_screenshot.width(), 60)

            # 4. Resize wide while Trim is still ON -> returns inline.
            set_width(1550, scale_pct=100)
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")
            self.assertTrue(app_obj.btn_trim_advanced.isVisible())

            # 5. Rapid animated toggles stay clean after cancel/reverse.
            set_width(1100, scale_pct=100)
            app_obj.custom_timeline.canvas._trim_mode = False
            app_obj.custom_timeline.is_trim_mode = False
            app_obj.btn_trim.setText(" Trim")
            sync_trim_tools_placement(app_obj, animate=True)
            self._flush()
            app_obj.custom_timeline.canvas._trim_mode = True
            app_obj.custom_timeline.is_trim_mode = True
            app_obj.btn_trim.setText(" Cancel")
            sync_trim_tools_placement(app_obj, animate=True)
            self._flush()
            cancel_portal_anim(app_obj.btn_screenshot)
            cancel_portal_anim(app_obj.btn_trim_advanced)
            set_trim(False, animate=False)
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertIsNone(app_obj.btn_screenshot.graphicsEffect())
            self.assertFalse(app_obj.btn_trim_advanced.isVisible())
        finally:
            cancel_portal_anim(app_obj.btn_screenshot)
            cancel_portal_anim(app_obj.btn_trim_advanced)
            host.close()

    def test_four_stage_progressive_compression_and_unwind(self) -> None:
        from steempeg.ui.player.controls.adaptive_trim_tools import sync_trim_tools_placement
        from steempeg.ui.player.controls.footer_pill_anim import cancel_portal_anim

        app_obj, host, set_trim, _set_width = self._build_footer_harness()
        try:
            footer = app_obj.player_footer_frame
            # Keep ui wide (>1280) like desktop 1K/2K while squeezing the player pane.
            app_obj.ui = type("_WideShell", (), {"width": staticmethod(lambda: 1920)})()

            def _set_player_width(pw: int) -> None:
                host.resize(pw, 200)
                footer.setFixedWidth(pw)
                self._flush()
                sync_trim_tools_placement(app_obj, animate=False)
                self._flush()

            set_trim(True, animate=False)

            # Stage 0: wide player pane -> everything stays inline, TA inside pill.
            _set_player_width(1400)
            self.assertEqual(app_obj._trim_tools_placement, "left")
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")

            # Stage 1: only Trim tools drop; Screenshot & markers stay inline, TA in pill.
            _set_player_width(1100)
            self.assertEqual(app_obj._trim_tools_placement, "below")
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")
            self.assertIs(app_obj.btn_trim_advanced.parentWidget(), app_obj.trim_tools_pill)

            # Stage 2: Row 1 overflows with Screenshot -> Screenshot portals left;
            # markers stay inline and TA stays inside trim_tools_pill.
            _set_player_width(880)
            self.assertEqual(app_obj._trim_tools_placement, "below")
            self.assertEqual(app_obj._screenshot_placement, "portal_left")
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")
            self.assertIs(app_obj.btn_trim_advanced.parentWidget(), app_obj.trim_tools_pill)

            # Stage 3: Row 1 still overflows without Screenshot -> markers drop and TA -> rail.
            _set_player_width(800)
            self.assertEqual(app_obj._trim_tools_placement, "below")
            self.assertEqual(app_obj._screenshot_placement, "portal_left")
            self.assertEqual(app_obj._marker_pill_placement, "below")
            self.assertEqual(app_obj._trim_advanced_placement, "rail")
            self.assertIsNot(app_obj.btn_trim_advanced.parentWidget(), app_obj.trim_tools_pill)

            # Clean monotonic unwind: Stage 3 -> Stage 2 -> Stage 1 -> Stage 0.
            _set_player_width(880)
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._screenshot_placement, "portal_left")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")

            _set_player_width(1100)
            self.assertEqual(app_obj._trim_tools_placement, "below")
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")

            _set_player_width(1400)
            self.assertEqual(app_obj._trim_tools_placement, "left")
            self.assertEqual(app_obj._screenshot_placement, "inline")
            self.assertEqual(app_obj._marker_pill_placement, "inline")
            self.assertEqual(app_obj._trim_advanced_placement, "pill")
        finally:
            cancel_portal_anim(app_obj.btn_screenshot)
            cancel_portal_anim(app_obj.btn_trim_advanced)
            host.close()


if __name__ == "__main__":
    unittest.main()
