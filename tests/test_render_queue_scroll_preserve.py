"""Regression tests for preserving Render Queue scroll position when deleting jobs."""
from __future__ import annotations

import os
import unittest
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QScrollArea, QVBoxLayout, QWidget

from steempeg.ui.render_queue_panel import RenderQueuePanel


class _FakeCard(QWidget):
    def __init__(self, job_id: str, height: int = 120) -> None:
        super().__init__()
        self._job_id = job_id
        self.setFixedHeight(height)


def _make_panel_stub() -> RenderQueuePanel:
    panel = RenderQueuePanel.__new__(RenderQueuePanel)
    panel._scroll = QScrollArea()
    panel._scroll.setWidgetResizable(True)
    panel._scroll.resize(320, 260)
    panel._content_stack = QWidget()
    panel._list_host = QWidget(panel._content_stack)
    panel._list_layout = QVBoxLayout(panel._list_host)
    panel._grid_host = QWidget(panel._content_stack)
    panel._grid_inner = QWidget(panel._grid_host)
    panel._grid_layout = QVBoxLayout(panel._grid_inner)
    panel._empty_center = QWidget(panel._content_stack)
    panel._scroll.setWidget(panel._content_stack)
    stack_lay = QVBoxLayout(panel._content_stack)
    stack_lay.addWidget(panel._list_host)
    panel._view_mode = "list"
    panel._jobs = []
    panel._selected_id = None
    panel._card_widgets = []
    panel._add_peek_key = None
    panel._peek_saved_v = None
    panel._peek_ghosts = []
    panel._applying_scroll = False
    panel._rest_vscroll = 0
    panel._hold_rest_scroll = False
    panel._empty_hint_dismissed = True
    panel._count_label = SimpleNamespace(setText=lambda _t: None)
    panel._btn_clear = SimpleNamespace(setEnabled=lambda _b: None)
    panel._view_chrome = None
    panel.clear_add_peek = lambda restore_scroll=False, restore_page=True: None  # type: ignore[assignment]
    panel._show_active_host = lambda: panel._list_host.show()  # type: ignore[assignment]
    panel._wire_card = lambda _card: None  # type: ignore[assignment]
    panel._refresh_list_card_widths = lambda: None  # type: ignore[assignment]
    panel._make_card = lambda job, selected=False: _FakeCard(job.id)  # type: ignore[assignment]
    panel._clear_cards = lambda: _clear_layout_cards(panel)  # type: ignore[assignment]
    panel._scroll.verticalScrollBar().valueChanged.connect(panel._on_queue_scroll)
    return panel


def _clear_layout_cards(panel: RenderQueuePanel) -> None:
    while panel._list_layout.count():
        item = panel._list_layout.takeAt(0)
        w = item.widget()
        if w is not None:
            w.setParent(None)
            w.deleteLater()
    panel._card_widgets.clear()
    # Simulate Qt firing valueChanged(0) while clearing cards.
    panel._scroll.verticalScrollBar().setValue(0)


class RenderQueueScrollPreserveTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def test_hold_scroll_position_survives_clear_and_rebuild_with_bottom_selected(self) -> None:
        panel = _make_panel_stub()
        jobs = [SimpleNamespace(id=f"job_{i}") for i in range(10)]
        panel._jobs = list(jobs)
        panel._selected_id = "job_9"
        panel._rebuild_cards()
        panel._scroll.show()
        self.qt.processEvents()

        bar = panel._scroll.verticalScrollBar()
        self.assertGreater(bar.maximum(), 200)
        user_pos = 180
        bar.setValue(user_pos)
        self.qt.processEvents()

        panel.hold_scroll_position()
        self.assertEqual(panel._rest_vscroll, user_pos)
        self.assertTrue(panel._hold_rest_scroll)

        # Remove job_2 while job_9 (bottom) remains selected.
        remaining = [j for j in jobs if j.id != "job_2"]
        panel.refresh(remaining, selected_id="job_9")
        self.qt.processEvents()

        self.assertEqual(bar.value(), user_pos)
        self.assertFalse(panel._hold_rest_scroll)


if __name__ == "__main__":
    unittest.main()
