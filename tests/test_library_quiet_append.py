"""Regression tests for Progressive grid layout sync and quiet-append card creation."""
from __future__ import annotations

import os
import unittest
from unittest.mock import MagicMock, patch

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QApplication, QListWidget, QTableWidget, QTableWidgetItem

from steempeg.ui.library.controller import LibraryMixin


class _FakeLibraryHost(LibraryMixin):
    def __init__(self) -> None:
        self.grid_clips = QListWidget()
        self.ui = type("_UI", (), {"table_clips": QTableWidget(0, 4)})()
        self._clips_progressive_active = True
        self._startup_settle_active = False
        self._clips_scan_active = False
        self._scan_append_new_only = False
        self._scan_inserted = 0
        self._scan_deferred_grid_rows = None
        self._publishing_scan_grid = False

    def _attach_clip_card_to_grid_item(self, item):
        return None

    def sync_clip_card_edge_roles(self) -> None:
        return None


class LibraryQuietAppendTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def _add_table_row(self, host: _FakeLibraryHost, path: str, *, hidden: bool = False) -> int:
        table = host.ui.table_clips
        row = table.rowCount()
        table.insertRow(row)
        item = QTableWidgetItem("Game")
        item.setData(Qt.UserRole, path)
        table.setItem(row, 0, item)
        table.setRowHidden(row, hidden)
        return row

    def test_fast_sync_grid_calls_do_items_layout_after_sort(self) -> None:
        host = _FakeLibraryHost()
        events: list[str] = []
        orig_sort = host.grid_clips.sortItems
        orig_layout = host.grid_clips.doItemsLayout

        def record_sort(order=Qt.AscendingOrder):
            events.append("sortItems")
            return orig_sort(order)

        def record_layout():
            events.append("doItemsLayout")
            return orig_layout()

        self._add_table_row(host, "/clips/clip_a")
        with (
            patch.object(host.grid_clips, "sortItems", side_effect=record_sort),
            patch.object(host.grid_clips, "doItemsLayout", side_effect=record_layout),
            patch.object(host, "_clips_refresh_viewport", return_value=None),
        ):
            host.fast_sync_grid()

        self.assertEqual(events, ["sortItems", "doItemsLayout"])

    def test_append_grid_card_materializes_only_small_live_quiet_append(self) -> None:
        host = _FakeLibraryHost()
        attach_mock = MagicMock(return_value=None)
        host._attach_clip_card_to_grid_item = attach_mock

        with patch(
            "steempeg.ui.library.controller._clips_card_cell_size",
            return_value=QSize(160, 120),
        ):
            # Normal scan under Progressive stays lazy.
            host._scan_append_new_only = False
            host._scan_inserted = 0
            row0 = self._add_table_row(host, "/clips/normal_scan")
            host._append_grid_card_for_row(row0)
            attach_mock.assert_not_called()

            # Small live quiet append materializes right away.
            host._scan_append_new_only = True
            host._scan_inserted = 0
            row1 = self._add_table_row(host, "/clips/live_new")
            host._append_grid_card_for_row(row1)
            self.assertEqual(attach_mock.call_count, 1)

            # Large offline catch-up (>= 8 inserted) stays lazy.
            attach_mock.reset_mock()
            host._scan_append_new_only = True
            host._scan_inserted = 8
            row2 = self._add_table_row(host, "/clips/bulk_catchup")
            host._append_grid_card_for_row(row2)
            attach_mock.assert_not_called()
