"""Unit tests for Go to Clip and Variant C selection jump (beacon + floating button)."""

from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QMouseEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from steempeg.render.queue import JobStatus, RenderJob, RenderJobSettings, RenderQueue
from steempeg.ui.interface_scale import InterfaceScale
from steempeg.ui.library.selection_jump import install_selection_jump_controller
from steempeg.ui.portable.queue_sidebar import _PortableQueueRow
from steempeg.ui.render_control.queue_ops import RenderQueueOpsMixin
from steempeg.ui.render_queue_grid import QueueGridJobCard
from steempeg.ui.render_queue_panel import QueueJobCard, RenderQueuePanel
from steempeg.ui.widgets.vertical_scrollbar import (
    SteempegVerticalScrollBar,
    ensure_steempg_vertical_scrollbar,
)


def _app() -> QApplication:
    inst = QApplication.instance()
    if inst is None:
        inst = QApplication([])
    return inst


def _make_job(job_id: str, clip_path: str, *, game: str = "Test Game") -> RenderJob:
    return RenderJob(
        id=job_id,
        clip_path=clip_path,
        game_name=game,
        clip_date="2026-12-30",
        clip_time="12:00",
        game_icon_path="",
        settings=RenderJobSettings(),
        status=JobStatus.QUEUED,
    )


class _DummyPulseCard(QWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.pulse_calls = 0

    def pulse_locate_highlight(self, duration_ms: int = 1100) -> None:
        self.pulse_calls += 1


class TestScrollbarSelectionBeacon(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_beacon_clamp_clear_and_paint(self) -> None:
        bar = SteempegVerticalScrollBar(Qt.Orientation.Vertical)
        bar.resize(12, 240)
        bar.setRange(0, 1000)
        bar.setPageStep(120)
        bar.show()

        self.assertIsNone(bar.selection_beacon())
        bar.set_selection_beacon(1.5)
        self.assertAlmostEqual(bar.selection_beacon(), 1.0)
        bar.set_selection_beacon(-0.5)
        self.assertAlmostEqual(bar.selection_beacon(), 0.0)

        # Off-thumb paint
        bar.setValue(0)
        bar.set_selection_beacon(0.85)
        pix_off = QPixmap(bar.size())
        bar.render(pix_off)
        self.assertFalse(pix_off.isNull())

        # On-thumb paint
        bar.setValue(850)
        pix_on = QPixmap(bar.size())
        bar.render(pix_on)
        self.assertFalse(pix_on.isNull())

        bar.set_selection_beacon(None)
        self.assertIsNone(bar.selection_beacon())
        bar.deleteLater()

    def test_beacon_click_emits_signal(self) -> None:
        bar = SteempegVerticalScrollBar(Qt.Orientation.Vertical)
        bar.resize(12, 240)
        bar.setRange(0, 1000)
        bar.setPageStep(100)
        bar.setValue(0)
        bar.set_selection_beacon(0.8)
        bar.show()

        groove = bar._groove_rect()
        beacon = bar._beacon_rect(groove)
        self.assertIsNotNone(beacon)

        clicked: list[bool] = []
        bar.beacon_clicked.connect(lambda: clicked.append(True))

        pos = QPointF(bar.width() * 0.5, beacon.center().y())
        ev = QMouseEvent(
            QEvent.Type.MouseButtonPress,
            pos,
            pos,
            Qt.MouseButton.LeftButton,
            Qt.MouseButton.LeftButton,
            Qt.KeyboardModifier.NoModifier,
        )
        bar.mousePressEvent(ev)
        self.assertEqual(clicked, [True])
        self.assertEqual(bar.value(), 0)
        bar.deleteLater()


class TestLibrarySelectionJumpController(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_grid_beacon_button_filter_sort_and_jump(self) -> None:
        grid = QListWidget()
        grid.setViewMode(QListWidget.ViewMode.IconMode)
        grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        grid.setUniformItemSizes(True)
        grid.setSpacing(8)
        grid.resize(320, 260)
        ensure_steempg_vertical_scrollbar(grid)

        cards: dict[int, _DummyPulseCard] = {}
        for i in range(40):
            it = QListWidgetItem()
            it.setSizeHint(QSize(140, 90))
            it.setData(Qt.ItemDataRole.UserRole, i)
            grid.addItem(it)
            card = _DummyPulseCard()
            grid.setItemWidget(it, card)
            cards[i] = card

        materialized: list[object] = []
        ctl = install_selection_jump_controller(
            grid,
            item_label="clip",
            on_jump_materialize=lambda item: materialized.append(item),
        )
        self.assertIsNotNone(ctl)
        grid.show()
        _app().processEvents()

        # Select item near the bottom while scrolled to top
        bottom_item = grid.item(36)
        grid.setCurrentItem(bottom_item)
        bottom_item.setSelected(True)
        grid.verticalScrollBar().setValue(0)
        ctl.sync()
        _app().processEvents()

        bar = grid.verticalScrollBar()
        self.assertIsInstance(bar, SteempegVerticalScrollBar)
        ratio_full = bar.selection_beacon()
        self.assertIsNotNone(ratio_full)
        self.assertGreater(ratio_full, 0.7)
        self.assertTrue(ctl.button().isVisible())
        self.assertEqual(ctl.button().direction(), "down")

        # Hide half the items before target (simulating filters) — beacon updates
        for i in range(0, 18):
            grid.item(i).setHidden(True)
        grid.doItemsLayout()
        _app().processEvents()
        ctl.sync()
        ratio_filtered = bar.selection_beacon()
        self.assertIsNotNone(ratio_filtered)
        self.assertNotAlmostEqual(ratio_filtered, ratio_full, places=2)

        # Hide selected item itself — beacon and button both hide
        bottom_item.setHidden(True)
        ctl.sync()
        self.assertIsNone(bar.selection_beacon())
        self.assertFalse(ctl.button().isVisible())

        # Unhide and jump via button click — scrolls into view, materializes, pulses, hides button
        bottom_item.setHidden(False)
        grid.doItemsLayout()
        _app().processEvents()
        grid.verticalScrollBar().setValue(0)
        ctl.sync()
        self.assertTrue(ctl.button().isVisible())

        ctl.button().click()
        _app().processEvents()
        self.assertIn(bottom_item, materialized)
        self.assertGreaterEqual(cards[36].pulse_calls, 1)
        self.assertFalse(ctl.button().isVisible())

        # Select top visible item while scrolled to bottom — button shows pointing up
        top_item = grid.item(18)
        grid.clearSelection()
        grid.setCurrentItem(top_item)
        top_item.setSelected(True)
        bar.setValue(bar.maximum())
        ctl.sync()
        self.assertTrue(ctl.button().isVisible())
        self.assertEqual(ctl.button().direction(), "up")

        grid.deleteLater()

    def test_table_beacon_and_jump(self) -> None:
        table = QTableWidget(40, 2)
        table.setHorizontalHeaderLabels(["Game", "Duration"])
        table.verticalHeader().setVisible(False)
        table.verticalHeader().setDefaultSectionSize(36)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.resize(320, 220)
        ensure_steempg_vertical_scrollbar(table)
        for r in range(40):
            table.setItem(r, 0, QTableWidgetItem(f"Clip {r}"))
            table.setItem(r, 1, QTableWidgetItem("0:10"))

        ctl = install_selection_jump_controller(table, item_label="video")
        table.show()
        _app().processEvents()

        table.selectRow(35)
        table.setCurrentCell(35, 0)
        bar = table.verticalScrollBar()
        bar.setValue(0)
        ctl.sync()
        self.assertIsNotNone(bar.selection_beacon())
        self.assertGreater(bar.selection_beacon(), 0.75)
        self.assertTrue(ctl.button().isVisible())
        self.assertEqual(ctl.button().direction(), "down")

        ctl.button().click()
        _app().processEvents()
        self.assertFalse(ctl.button().isVisible())

        table.deleteLater()

    def test_button_size_scaling_and_gutter_centering(self) -> None:
        grid = QListWidget()
        grid.setViewMode(QListWidget.ViewMode.IconMode)
        grid.setResizeMode(QListWidget.ResizeMode.Adjust)
        grid.setUniformItemSizes(True)
        grid.setSpacing(15)
        grid.setGridSize(QSize(130 + 15, 80 + 15))
        # Wide single column leaving a clear ~62px gutter beside the scrollbar
        grid.resize(220, 260)
        ensure_steempg_vertical_scrollbar(grid)

        for i in range(12):
            it = QListWidgetItem()
            it.setSizeHint(QSize(130, 80))
            it.setData(Qt.ItemDataRole.UserRole, i)
            grid.addItem(it)
            card = _DummyPulseCard()
            card.setFixedSize(130, 80)
            grid.setItemWidget(it, card)

        ctl = install_selection_jump_controller(grid, item_label="clip")
        grid.show()
        _app().processEvents()

        btn = ctl.button()
        self.assertEqual(btn.width(), 34)
        self.assertEqual(btn.height(), 34)

        bottom_item = grid.item(11)
        grid.setCurrentItem(bottom_item)
        bottom_item.setSelected(True)
        grid.verticalScrollBar().setValue(0)
        ctl.sync()
        self.assertTrue(btn.isVisible())

        # Check horizontal centering inside the gutter between painted card edge and scrollbar track
        bar = grid.verticalScrollBar()
        bar_origin = bar.mapTo(grid, QPoint(0, 0))
        track_left = bar_origin.x() + bar._groove_rect().left()
        content_right = ctl._visible_grid_content_right(grid)
        gutter = track_left - content_right
        self.assertGreaterEqual(gutter, btn.width() - 4)
        left_gap = btn.x() - content_right
        right_gap = track_left - (btn.x() + btn.width())
        self.assertLessEqual(abs(left_gap - right_gap), 1)

        # Scaled mode (125 / 100) enlarges button proportionally and paints cleanly
        ctl.apply_scale(InterfaceScale(125, 100))
        self.assertEqual(btn.width(), round(34 * 1.25))
        self.assertEqual(btn.height(), round(34 * 1.25))
        pix = QPixmap(btn.size())
        pix.fill(Qt.GlobalColor.transparent)
        btn.render(pix)
        self.assertFalse(pix.isNull())

        # QT Live native mode (125 / 125) keeps logical size 34 without double-scaling
        ctl.apply_scale(InterfaceScale(125, 125))
        self.assertEqual(btn.width(), 34)
        self.assertEqual(btn.height(), 34)
        self.assertTrue(ctl._settle_timer.isActive())

        # Wide gutter (> 2.1 * button width) hugs the vertical scrollbar cleanly
        # Width 280 fits only 1 column (145px), leaving >115px gutter.
        grid.resize(280, 260)
        _app().processEvents()
        ctl.sync()
        bar_origin = bar.mapTo(grid, QPoint(0, 0))
        track_left = bar_origin.x() + bar._groove_rect().left()
        content_right = ctl._visible_grid_content_right(grid)
        gutter = track_left - content_right
        self.assertGreater(gutter, round(btn.width() * 2.1))
        expected_gap = max(8, round(btn.width() * 0.28))
        self.assertEqual(track_left - (btn.x() + btn.width()), expected_gap)

        grid.deleteLater()


class _FakeGoToHost(RenderQueueOpsMixin):
    def __init__(self, queue: RenderQueue, tmp_dir: str) -> None:
        self.render_queue = queue
        self.ui = QWidget()
        self.ui.table_clips = QTableWidget(0, 1)
        self.grid_clips = QListWidget()
        self.table_rendered = QTableWidget(0, 1)
        self.grid_rendered = QListWidget()
        self._tmp_dir = tmp_dir
        self._rendered_media_path = ""
        self._active_preview_path = ""
        self.statuses: list[str] = []
        self.activated_jobs: list[str] = []
        self.show_clips_calls = 0
        self.show_rendered_calls = 0
        self.materialized: list[object] = []

    def _is_rendered_export_path(self, path: str) -> bool:
        return bool(path) and path.lower().endswith((".mp4", ".mkv"))

    def _is_clip_actively_previewing(self, path: str) -> bool:
        if not self._active_preview_path:
            return False
        return os.path.normcase(os.path.normpath(path)) == os.path.normcase(
            os.path.normpath(self._active_preview_path)
        )

    def _show_clips_panel_for_source_jump(self) -> None:
        self.show_clips_calls += 1

    def _show_rendered_panel_for_source_jump(self) -> None:
        self.show_rendered_calls += 1

    def _materialize_clip_grid_item(self, item) -> None:
        self.materialized.append(item)
        self.grid_clips.setItemWidget(item, _DummyPulseCard())

    def _materialize_rendered_grid_item(self, item) -> None:
        self.materialized.append(item)
        self.grid_rendered.setItemWidget(item, _DummyPulseCard())

    def activate_queue_job(self, job_id: str) -> None:
        self.activated_jobs.append(job_id)

    def set_status(self, text: str) -> None:
        self.statuses.append(text)


class TestGoToQueueJobClip(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_visible_clip_scrolls_and_pulses_without_disrupting_playback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "clip_123")
            os.makedirs(clip_dir)
            queue = RenderQueue()
            job = _make_job("j1", clip_dir)
            queue.add(job)
            host = _FakeGoToHost(queue, tmp)

            host.ui.table_clips.setRowCount(1)
            titem = QTableWidgetItem("Clip")
            titem.setData(Qt.ItemDataRole.UserRole, clip_dir)
            host.ui.table_clips.setItem(0, 0, titem)

            gitem = QListWidgetItem()
            gitem.setData(Qt.ItemDataRole.UserRole, 0)
            gitem.setData(Qt.ItemDataRole.UserRole + 1, clip_dir)
            host.grid_clips.addItem(gitem)

            ok = host.go_to_queue_job_clip("j1")
            self.assertTrue(ok)
            self.assertEqual(host.show_clips_calls, 1)
            self.assertEqual(host.activated_jobs, [])
            self.assertEqual(host.materialized, [gitem])
            card = host.grid_clips.itemWidget(gitem)
            self.assertEqual(card.pulse_calls, 1)
            host.ui.deleteLater()

    def test_hidden_filtered_clip_keeps_filter_and_shows_video(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "clip_filtered")
            os.makedirs(clip_dir)
            queue = RenderQueue()
            queue.add(_make_job("j1", clip_dir))
            host = _FakeGoToHost(queue, tmp)

            host.ui.table_clips.setRowCount(1)
            titem = QTableWidgetItem("Clip")
            titem.setData(Qt.ItemDataRole.UserRole, clip_dir)
            host.ui.table_clips.setItem(0, 0, titem)
            host.ui.table_clips.setRowHidden(0, True)

            ok = host.go_to_queue_job_clip("j1")
            self.assertTrue(ok)
            self.assertTrue(host.ui.table_clips.isRowHidden(0))
            self.assertEqual(host.activated_jobs, ["j1"])
            self.assertTrue(any("hidden by active filters" in s for s in host.statuses))

            # Already previewing the same clip should not reload
            host.activated_jobs.clear()
            host._active_preview_path = clip_dir
            ok2 = host.go_to_queue_job_clip("j1")
            self.assertTrue(ok2)
            self.assertEqual(host.activated_jobs, [])
            host.ui.deleteLater()

    def test_visible_rendered_file_switches_tab_without_playback_reload(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            vid = os.path.join(tmp, "export.mp4")
            with open(vid, "wb") as fh:
                fh.write(b"fake")
            queue = RenderQueue()
            queue.add(_make_job("jr", vid))
            host = _FakeGoToHost(queue, tmp)

            host.table_rendered.setRowCount(1)
            titem = QTableWidgetItem("Export")
            titem.setData(Qt.ItemDataRole.UserRole, vid)
            host.table_rendered.setItem(0, 0, titem)

            gitem = QListWidgetItem()
            gitem.setData(Qt.ItemDataRole.UserRole, 0)
            gitem.setData(Qt.ItemDataRole.UserRole + 1, vid)
            host.grid_rendered.addItem(gitem)

            ok = host.go_to_queue_job_clip("jr")
            self.assertTrue(ok)
            self.assertEqual(host.show_rendered_calls, 1)
            self.assertEqual(host.activated_jobs, [])
            self.assertEqual(host.materialized, [gitem])
            self.assertEqual(host.grid_rendered.itemWidget(gitem).pulse_calls, 1)
            host.ui.deleteLater()

    def test_missing_clip_warns_and_returns_false(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            missing = os.path.join(tmp, "gone_clip")
            queue = RenderQueue()
            queue.add(_make_job("jm", missing))
            host = _FakeGoToHost(queue, tmp)
            with patch("steempeg.ui.render_control.queue_ops.steempeg_warning") as warn:
                ok = host.go_to_queue_job_clip("jm")
            self.assertFalse(ok)
            warn.assert_called_once()
            host.ui.deleteLater()


class TestQueueCardGoToSignal(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _app()

    def test_cards_expose_signal_and_panel_forwards_it(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            job = _make_job("jx", tmp)
            list_card = QueueJobCard(job, cache_dir=tmp)
            grid_card = QueueGridJobCard(job, cache_dir=tmp)
            portable_row = _PortableQueueRow(job, 1, False, cache_dir=tmp)
            panel = RenderQueuePanel("list")

            received: list[str] = []
            panel.job_go_to_clip_requested.connect(received.append)
            panel._wire_card(list_card)
            list_card.go_to_clip_requested.emit("jx")
            self.assertEqual(received, ["jx"])

            grid_seen: list[str] = []
            grid_card.go_to_clip_requested.connect(grid_seen.append)
            grid_card.go_to_clip_requested.emit("jx")
            self.assertEqual(grid_seen, ["jx"])

            port_seen: list[str] = []
            portable_row.go_to_clip_requested.connect(port_seen.append)
            portable_row.go_to_clip_requested.emit("jx")
            self.assertEqual(port_seen, ["jx"])

            for w in (list_card, grid_card, portable_row, panel):
                w.deleteLater()


if __name__ == "__main__":
    unittest.main()
