"""Unit and offscreen Qt tests for the Library Tags system across all three tabs."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
)

from steempeg.core.library_tags import (  # noqa: E402
    UNTAGGED_FILTER_KEY,
    LibraryTagStore,
    normalize_hex_color,
    normalize_tag_item_key,
)
from steempeg.ui.library import filter_persist as fpersist  # noqa: E402
from steempeg.ui.library.filters import FilterMenu  # noqa: E402
from steempeg.ui.library.grid_view import ClipCard  # noqa: E402
from steempeg.ui.library.rendered_filters import RenderedFilterMenu  # noqa: E402
from steempeg.ui.library.screenshot_photo import ScreenshotPhoto  # noqa: E402
from steempeg.ui.library.screenshots_filters import ScreenshotsFilterMenu  # noqa: E402
from steempeg.ui.library.tags_menu import TagsMenu  # noqa: E402
from steempeg.ui.widgets.tag_strip_marquee import TagStripMarquee  # noqa: E402
from steempeg.ui.widgets.tags_pill_button import TagsPillButton  # noqa: E402


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


class _DummyUI:
    def __init__(self, table_clips: QTableWidget) -> None:
        self.table_clips = table_clips


class _FakeApp:
    """Minimal host implementing the attributes used by FilterMenu / TagsMenu."""

    def __init__(self, tag_store: LibraryTagStore) -> None:
        self.tag_store = tag_store
        self.clips_folders: list[str] = []
        self.saved_filter_state = None
        self._rendered_filter_games = None
        self._rendered_filter_types = None
        self._rendered_filter_tags = None
        self._screenshots_filter_games = None
        self._screenshots_filter_folders = None
        self._screenshots_filter_tags = None
        self.ui = _DummyUI(QTableWidget(0, 4))
        self.table_rendered = QTableWidget(0, 4)
        self.grid_screenshots = QListWidget()
        self.badge_syncs = 0

    def _apply_rendered_filters(self) -> None:
        pass

    def _apply_screenshots_filters(self) -> None:
        pass

    def _persist_library_filter_memory(self) -> None:
        pass

    def sync_filter_pill_badge(self) -> None:
        self.badge_syncs += 1

    def _library_filter_row_matches(self, row: int, saved: dict) -> bool:
        item = self.ui.table_clips.item(row, 0)
        if item is None:
            return False
        if "tags" in saved and saved.get("tags") is not None:
            return self.tag_store.item_matches_tag_filter(
                "clips", str(item.data(Qt.ItemDataRole.UserRole) or ""), set(saved["tags"])
            )
        return True


class LibraryTagStoreTests(unittest.TestCase):
    def test_crud_persistence_and_delete_cascade(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "library_tags.json")
            store = LibraryTagStore(path)
            t1 = store.create_tag("Boss Fight", "#F06565")
            t2 = store.create_tag("Funny")
            self.assertEqual(t1.color, "#f06565")
            self.assertNotEqual(t1.color, t2.color)

            with self.assertRaises(ValueError):
                store.create_tag("boss fight")
            with self.assertRaises(ValueError):
                store.create_tag("   ")

            clip_a = r"D:\Steam\userdata\1\clips\clip_3513350_20261201_120000"
            clip_moved = r"E:\Archive\clips\CLIP_3513350_20261201_120000"
            ren_a = os.path.join(tmp, "video.mp4")
            shot_a = os.path.join(tmp, "shot.png")

            self.assertEqual(
                normalize_tag_item_key("clips", clip_a),
                normalize_tag_item_key("clips", clip_moved),
            )
            self.assertEqual(normalize_hex_color("4AA3FF"), "#4aa3ff")
            self.assertEqual(normalize_hex_color("not-a-color", fallback="#123456"), "#123456")

            store.set_tag_on_items("clips", [clip_a], t1.id, True)
            store.set_tag_on_items("rendered", [ren_a], t1.id, True)
            store.set_tag_on_items("screenshots", [shot_a], t2.id, True)
            self.assertEqual(store.total_usage_count(t1.id), 2)

            reloaded = LibraryTagStore(path)
            self.assertEqual(reloaded.tag_ids_for_item("clips", clip_moved), [t1.id])
            self.assertEqual(reloaded.tag_ids_for_item("rendered", ren_a), [t1.id])
            self.assertEqual(reloaded.tag_ids_for_item("screenshots", shot_a), [t2.id])

            reloaded.rename_tag(t1.id, "Highlight")
            reloaded.recolor_tag(t1.id, "#2ec4b6")
            self.assertEqual(
                reloaded.tag_badges_for_item("clips", clip_moved),
                [("Highlight", "#2ec4b6")],
            )

            self.assertTrue(
                reloaded.item_matches_tag_filter("clips", clip_moved, {t1.id})
            )
            self.assertFalse(
                reloaded.item_matches_tag_filter("clips", clip_moved, {t2.id})
            )
            self.assertFalse(
                reloaded.item_matches_tag_filter("clips", clip_moved, {UNTAGGED_FILTER_KEY})
            )
            self.assertTrue(
                reloaded.item_matches_tag_filter(
                    "clips", "clip_untagged_001", {UNTAGGED_FILTER_KEY}
                )
            )
            self.assertTrue(reloaded.item_matches_tag_filter("clips", clip_moved, None))
            self.assertFalse(reloaded.item_matches_tag_filter("clips", clip_moved, set()))

            affected = reloaded.delete_tag(t1.id)
            self.assertEqual(affected, 2)
            self.assertEqual(reloaded.tag_ids_for_item("clips", clip_moved), [])
            self.assertEqual(reloaded.tag_ids_for_item("rendered", ren_a), [])
            self.assertEqual(reloaded.tag_ids_for_item("screenshots", shot_a), [t2.id])

    def test_toggle_and_selection_state(self) -> None:
        store = LibraryTagStore()
        t = store.create_tag("Meme")
        paths = ["clip_1", "clip_2"]
        self.assertEqual(store.selection_tag_state("clips", paths, t.id), "none")
        store.set_tag_on_items("clips", ["clip_1"], t.id, True)
        self.assertEqual(store.selection_tag_state("clips", paths, t.id), "some")
        self.assertTrue(store.toggle_tag_on_items("clips", paths, t.id))
        self.assertEqual(store.selection_tag_state("clips", paths, t.id), "all")
        self.assertFalse(store.toggle_tag_on_items("clips", paths, t.id))
        self.assertEqual(store.selection_tag_state("clips", paths, t.id), "none")


class FilterPersistTagsTests(unittest.TestCase):
    def test_roundtrip_all_scopes_backward_compatible(self) -> None:
        clips_payload = fpersist.encode_clips_filters(
            {"active": True, "games": [], "types": [], "health": [], "folders": [], "tags": ["tag_1"]}
        )
        self.assertIsNotNone(clips_payload)
        decoded_clips = fpersist.decode_clips_filters(clips_payload)
        self.assertEqual(decoded_clips["tags"], ["tag_1"])

        ren_payload = fpersist.encode_rendered_filters(None, None, {"tag_a", UNTAGGED_FILTER_KEY})
        self.assertEqual(fpersist.decode_rendered_filters(ren_payload), (None, None))
        self.assertEqual(
            fpersist.decode_rendered_tag_filter(ren_payload),
            {"tag_a", UNTAGGED_FILTER_KEY},
        )
        self.assertIsNone(fpersist.encode_rendered_filters(None, None, None))

        shot_payload = fpersist.encode_screenshots_filters({"WuWa"}, None, {"tag_b"})
        self.assertEqual(fpersist.decode_screenshots_filters(shot_payload), ({"WuWa"}, None))
        self.assertEqual(fpersist.decode_screenshots_tag_filter(shot_payload), {"tag_b"})
        self.assertIsNone(fpersist.encode_screenshots_filters(None, None, None))


if __name__ == "__main__":
    unittest.main()
