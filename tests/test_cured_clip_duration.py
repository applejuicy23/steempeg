"""Regression tests for backfilling missing clip durations on Cured/live clips."""
from __future__ import annotations

import os
import tempfile
import unittest
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from steempeg.ui.library.controller import LibraryMixin, _CLIP_CURED_ROLE


class _FakeCard(QWidget):
    def __init__(self, initial_footer: str = "") -> None:
        super().__init__()
        self.date_lbl = QLabel(initial_footer)
        self.footer_updates: list[str] = []

    def set_date_footer(self, text: str) -> None:
        self.footer_updates.append(text)
        self.date_lbl.setText(text)


class _FakeLibraryHost(LibraryMixin):
    def __init__(self) -> None:
        self.grid_clips = QListWidget()
        self.ui = SimpleNamespace(table_clips=QTableWidget(0, 4))
        self._library_clip_rows: list[SimpleNamespace] = []
        self.persist_calls = 0
        self.rebuilt_footers: list[str] = []
        self._preview_clip_path: str | None = None
        self.current_clip_duration_sec: float | None = None
        self.player = None

    def _persist_clips_library_snapshot(self) -> None:
        self.persist_calls += 1

    def build_netflix_grid(self) -> None:
        self.rebuilt_footers.clear()
        table = self.ui.table_clips
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            date_item = table.item(row, 2)
            dur_item = table.item(row, 3)
            title = name_item.text() if name_item else ""
            date_raw = date_item.text() if date_item else ""
            dur_raw = dur_item.text() if dur_item else ""
            self.rebuilt_footers.append(self._clip_card_footer_text(title, date_raw, dur_raw))


class CuredClipDurationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        cls.qt = QApplication.instance() or QApplication([])

    def _add_row(
        self,
        host: _FakeLibraryHost,
        path: str,
        *,
        title: str = "Wuthering Waves",
        date_text: str = "24 December 2026\n10:48 PM",
        duration_text: str = "—",
    ) -> tuple[int, _FakeCard]:
        table = host.ui.table_clips
        row = table.rowCount()
        table.insertRow(row)

        name_item = QTableWidgetItem(title)
        name_item.setData(Qt.UserRole, path)
        table.setItem(row, 0, name_item)

        date_item = QTableWidgetItem(date_text)
        table.setItem(row, 2, date_item)

        dur_item = QTableWidgetItem(duration_text)
        table.setItem(row, 3, dur_item)

        host._library_clip_rows.append(
            SimpleNamespace(full_path=path, duration_str=duration_text)
        )

        gitem = QListWidgetItem()
        gitem.setData(Qt.UserRole + 1, path)
        host.grid_clips.addItem(gitem)
        card = _FakeCard(host._clip_card_footer_text(title, date_text, duration_text))
        host.grid_clips.setItemWidget(gitem, card)
        return row, card

    def test_apply_cured_status_reads_salvage_mpd_duration_and_updates_row_and_card(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "fg_3513350_20261224_224800")
            video_dir = os.path.join(clip_dir, "video", "fg_session")
            os.makedirs(video_dir, exist_ok=True)
            with open(os.path.join(video_dir, "session_salvage.mpd"), "w", encoding="utf-8") as fh:
                fh.write('<MPD mediaPresentationDuration="PT3.2S"></MPD>')

            host = _FakeLibraryHost()
            row, card = self._add_row(host, clip_dir, duration_text="—")

            host._apply_cured_status_to_library_row(clip_dir)

            self.assertTrue(host.ui.table_clips.item(row, 0).data(_CLIP_CURED_ROLE))
            self.assertEqual(host.ui.table_clips.item(row, 3).text(), "3s")
            self.assertEqual(host._library_clip_rows[0].duration_str, "3s")
            self.assertEqual(host.persist_calls, 1)
            self.assertEqual(card.date_lbl.text(), "24 December 2026\n10:48 PM • 3s")
            self.assertEqual(host.rebuilt_footers, ["24 December 2026\n10:48 PM • 3s"])

    def test_apply_cured_status_falls_back_to_current_clip_duration_sec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            clip_dir = os.path.join(tmp, "fg_3513350_20261224_224801")
            os.makedirs(clip_dir, exist_ok=True)

            host = _FakeLibraryHost()
            host._preview_clip_path = clip_dir
            host.current_clip_duration_sec = 2.7
            row, card = self._add_row(host, clip_dir, duration_text="--:--")

            host._apply_cured_status_to_library_row(clip_dir)

            self.assertEqual(host.ui.table_clips.item(row, 3).text(), "2s")
            self.assertEqual(host._library_clip_rows[0].duration_str, "2s")
            self.assertEqual(host.persist_calls, 1)
            self.assertEqual(card.date_lbl.text(), "24 December 2026\n10:48 PM • 2s")
            self.assertEqual(host.rebuilt_footers, ["24 December 2026\n10:48 PM • 2s"])

    def test_fill_missing_duration_updates_placeholders_and_preserves_known_duration(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dash_clip = os.path.join(tmp, "clip_dash")
            col_clip = os.path.join(tmp, "clip_col")
            known_clip = os.path.join(tmp, "clip_known")

            host = _FakeLibraryHost()
            row_dash, card_dash = self._add_row(host, dash_clip, duration_text="—")
            row_col, card_col = self._add_row(host, col_clip, duration_text="--:--")
            row_known, card_known = self._add_row(host, known_clip, duration_text="25s")

            self.assertTrue(host._fill_missing_clip_row_duration(dash_clip, 3.4))
            self.assertEqual(host.ui.table_clips.item(row_dash, 3).text(), "3s")
            self.assertEqual(card_dash.footer_updates, ["24 December 2026\n10:48 PM • 3s"])

            self.assertTrue(host._fill_missing_clip_row_duration(col_clip, 65.0))
            self.assertEqual(host.ui.table_clips.item(row_col, 3).text(), "1m 5s")
            self.assertEqual(card_col.footer_updates, ["24 December 2026\n10:48 PM • 1m 5s"])

            self.assertFalse(host._fill_missing_clip_row_duration(known_clip, 99.0))
            self.assertEqual(host.ui.table_clips.item(row_known, 3).text(), "25s")
            self.assertEqual(card_known.footer_updates, [])
            self.assertEqual(host.persist_calls, 2)


if __name__ == "__main__":
    unittest.main()
