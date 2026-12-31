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


class TagsWidgetAndMenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def test_tag_strip_marquee_and_clip_card_layouts(self) -> None:
        strip = TagStripMarquee()
        strip.resize(90, 16)
        strip.set_tags([("Boss Fight", "#f06565"), ("Very Long Tag Name", "#4aa3ff")])
        strip._recompute_overflow()
        self.assertGreater(strip._max_offset, 0.0)
        strip.set_tags([("Ok", "#4cd97b")])
        strip._recompute_overflow()
        self.assertEqual(strip._max_offset, 0.0)

        card_big = ClipCard("WuWa", "27 Oct 2026\n11:58 PM • 4m", "CLIP", "", "", 0, card_size="big")
        self.assertTrue(card_big._tag_strip.isHidden())
        self.assertEqual(card_big._left_footer_layout.contentsMargins().bottom(), 2)
        card_big.set_tags([("Boss", "#f06565"), ("Clutch", "#4cd97b")])
        self.assertFalse(card_big._tag_strip.isHidden())
        self.assertEqual(card_big._left_footer_layout.contentsMargins().bottom(), 5)
        self.assertEqual(card_big.toolTip(), "")
        self.assertEqual([t[0] for t in card_big._tag_strip._tags], ["Boss", "Clutch"])
        card_big.set_tags([])
        self.assertTrue(card_big._tag_strip.isHidden())
        self.assertEqual(card_big._left_footer_layout.contentsMargins().bottom(), 2)

        for size in ("medium", "small"):
            card = ClipCard("WuWa", "27 Oct", "CLIP", "", "", 0, card_size=size)
            self.assertTrue(card._tag_dots.isHidden())
            card.set_tags([("Funny", "#e6c84c")])
            self.assertFalse(card._tag_dots.isHidden())
            if size == "small":
                self.assertIn("WuWa", card.toolTip())
                self.assertIn("Tags: Funny", card.toolTip())
            else:
                self.assertEqual(card.toolTip(), "")
            self.assertEqual([t[0] for t in card._tag_dots._tags], ["Funny"])

        for size in ("big", "medium", "small"):
            photo = ScreenshotPhoto(
                "",
                title="WuWa",
                subtitle="Steam · 27 Oct",
                card_size=size,
                tags=[("Favorite", "#b29ae7"), ("Boss", "#f06565")],
            )
            self.assertIn("Tags: Favorite, Boss", photo.toolTip())
            photo.grab()  # smoke-test paintEvent with tags across all sizes

    def test_tags_pill_button_and_tags_menu_inline_crud(self) -> None:
        store = LibraryTagStore()
        app = _FakeApp(store)
        pill = TagsPillButton()
        self.assertEqual(pill.objectName(), "TagsPillHost")
        pill.set_active_count(2)
        self.assertIn("2 active tags", pill.toolTip())
        pill.set_active_count(0)
        self.assertEqual(pill.toolTip(), "Tags")

        menu = TagsMenu()
        changed: list[int] = []
        toggled: list[str] = []
        menu.tags_changed.connect(lambda: changed.append(1))
        menu.tag_filter_toggled.connect(lambda tid: toggled.append(tid))
        menu.refresh(
            app,
            scope="clips",
            active_tag_ids=None,
            item_counts={},
            pending_assign=("clips", ["clip_123"]),
        )
        menu.input_new_tag.setText("Boss Fight")
        menu._create_tag()
        tags = store.list_tags()
        self.assertEqual(len(tags), 1)
        self.assertEqual(tags[0].name, "Boss Fight")
        self.assertEqual(store.tag_ids_for_item("clips", "clip_123"), [tags[0].id])
        self.assertEqual(len(changed), 1)

        # Two-click inline delete confirm because tag is in use.
        menu.refresh(
            app,
            scope="clips",
            active_tag_ids={tags[0].id},
            item_counts={tags[0].id: 1},
        )
        self.assertFalse(menu.btn_show_all.isHidden())
        row = menu._rows[0]
        row.btn_filter.click()
        self.assertEqual(toggled, [tags[0].id])

        row._on_delete_clicked()
        self.assertEqual(row.btn_delete.text(), "Delete?")
        self.assertEqual(len(store.list_tags()), 1)
        row._on_delete_clicked()
        self.assertEqual(len(store.list_tags()), 0)

    def test_tags_menu_color_picker_toggle_and_live_create_resize(self) -> None:
        store = LibraryTagStore()
        app = _FakeApp(store)
        t1 = store.create_tag("Hatsune Miku", "#6e85ff")

        menu = TagsMenu()
        menu.tags_changed.connect(
            lambda: menu.refresh(
                app,
                scope="clips",
                active_tag_ids=None,
                item_counts={t.id: 0 for t in store.list_tags()},
            )
        )
        menu.refresh(
            app,
            scope="clips",
            active_tag_ids=None,
            item_counts={t1.id: 1},
        )
        menu.show()
        QApplication.processEvents()
        initial_h = menu.height()
        initial_list_h = menu._list_capsule.height()

        # Toggling create color picker open grows the popup; closing restores height.
        menu.btn_create_color.click()
        QApplication.processEvents()
        self.assertGreater(menu.height(), initial_h)
        menu.btn_create_color.click()
        QApplication.processEvents()
        self.assertLessEqual(abs(menu.height() - initial_h), 2)
        self.assertLessEqual(abs(menu._list_capsule.height() - initial_list_h), 2)

        # Adding a second tag while open fits both rows with scrollbar at 0.
        menu.input_new_tag.setText("Wuthering Waves")
        menu._create_tag()
        QApplication.processEvents()
        self.assertEqual(len(menu._rows), 2)
        expected_rows_h = sum(r.sizeHint().height() for r in menu._rows) + menu._rows_layout.spacing()
        self.assertGreaterEqual(menu._scroll.height(), expected_rows_h)
        self.assertEqual(menu._scroll.verticalScrollBar().value(), 0)
        menu.close()

    def test_filter_menus_hide_tags_when_empty_and_filter_when_present(self) -> None:
        store = LibraryTagStore()
        app = _FakeApp(store)

        # Seed clips table
        app.ui.table_clips.setRowCount(2)
        for r, (g, clip_p) in enumerate([("WuWa", "clip_1"), ("WuWa", "clip_2")]):
            gi = QTableWidgetItem(g)
            gi.setData(Qt.ItemDataRole.UserRole, clip_p)
            app.ui.table_clips.setItem(r, 0, gi)
            app.ui.table_clips.setItem(r, 1, QTableWidgetItem("CLIP"))
            app.ui.table_clips.setItem(r, 2, QTableWidgetItem("27 December 2026 11:00 PM"))
            app.ui.table_clips.setItem(r, 3, QTableWidgetItem("00:30"))

        # Seed rendered table
        app.table_rendered.setRowCount(2)
        for r, fpath in enumerate(["a.mp4", "b.mp4"]):
            ni = QTableWidgetItem("WuWa")
            ni.setData(Qt.ItemDataRole.UserRole, fpath)
            ni.setData(Qt.ItemDataRole.UserRole + 2, "WuWa")
            ti = QTableWidgetItem("MP4")
            ti.setData(Qt.ItemDataRole.UserRole + 3, "MP4")
            app.table_rendered.setItem(r, 0, ni)
            app.table_rendered.setItem(r, 1, ti)

        # Seed screenshots grid
        from steempeg.ui.library.rendered_library import (
            _SHOT_GAME_ROLE,
            _SHOT_SOURCE_ROLE,
        )

        for spath in ("s1.png", "s2.png"):
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, spath)
            it.setData(_SHOT_GAME_ROLE, "WuWa")
            it.setData(_SHOT_SOURCE_ROLE, "steempeg")
            app.grid_screenshots.addItem(it)

        # With 0 tags: all three filter menus hide the Tags capsule.
        clips_menu = FilterMenu()
        clips_menu.gather_statistics(app)
        self.assertTrue(clips_menu._tags_capsule.isHidden())

        ren_menu = RenderedFilterMenu()
        ren_menu.gather_statistics(app)
        self.assertTrue(ren_menu._tags_capsule.isHidden())

        shot_menu = ScreenshotsFilterMenu()
        shot_menu.gather_statistics(app)
        self.assertTrue(shot_menu._tags_capsule.isHidden())

        # Create 1 tag and assign it to item #1 in every scope.
        tag = store.create_tag("Best", "#4cd97b")
        store.set_tag_on_items("clips", ["clip_1"], tag.id, True)
        store.set_tag_on_items("rendered", ["a.mp4"], tag.id, True)
        store.set_tag_on_items("screenshots", ["s1.png"], tag.id, True)

        clips_menu.gather_statistics(app)
        self.assertFalse(clips_menu._tags_capsule.isHidden())
        self.assertEqual(clips_menu.tags_layout.count(), 2)  # Best + Untagged
        clips_menu.tags_layout.itemAt(1).widget().setChecked(False)  # uncheck Untagged
        clips_menu.update_live_count()
        self.assertEqual(clips_menu.btn_apply.text(), "Apply Filters (1)")
        clips_menu.apply_filters()
        self.assertEqual(app.saved_filter_state["tags"], [tag.id])
        self.assertFalse(app.ui.table_clips.isRowHidden(0))
        self.assertTrue(app.ui.table_clips.isRowHidden(1))

        ren_menu.gather_statistics(app)
        self.assertFalse(ren_menu._tags_capsule.isHidden())
        ren_menu._tag_buttons[UNTAGGED_FILTER_KEY].setChecked(False)
        self.assertEqual(ren_menu._live_match_count(), 1)
        ren_menu._apply()
        self.assertEqual(app._rendered_filter_tags, {tag.id})

        shot_menu.gather_statistics(app)
        self.assertFalse(shot_menu._tags_capsule.isHidden())
        shot_menu._tag_buttons[UNTAGGED_FILTER_KEY].setChecked(False)
        self.assertEqual(shot_menu._live_match_count(), 1)
        shot_menu._apply()
        self.assertEqual(app._screenshots_filter_tags, {tag.id})

    def test_context_menu_tags_submenu(self) -> None:
        from steempeg.ui.library.controller import LibraryMixin

        store = LibraryTagStore()
        t1 = store.create_tag("Alpha", "#f06565")
        t2 = store.create_tag("Beta", "#4aa3ff")
        store.set_tag_on_items("clips", ["clip_1"], t1.id, True)

        class _Host(LibraryMixin):
            def __init__(self, s: LibraryTagStore) -> None:
                self.tag_store = s

        host = _Host(store)
        menu = QMenu()
        host._populate_tags_submenu(menu, "clips", ["clip_1", "clip_2"])
        sub = menu.actions()[0].menu()
        self.assertIsNotNone(sub)
        labels = [a.text() for a in sub.actions() if not a.isSeparator()]
        self.assertEqual(labels, ["◐ Alpha", "Beta", "＋ New tag…"])
        self.assertEqual(store.tag_ids_for_item("clips", "clip_1"), [t1.id])
        self.assertNotEqual(t1.id, t2.id)

    def test_tags_menu_add_button_accent_and_disabled_styles(self) -> None:
        from steempeg.ui import pro_appearance as pa

        store = LibraryTagStore()
        app = _FakeApp(store)
        menu = TagsMenu()
        menu.refresh(app, scope="clips", active_tag_ids=None, item_counts={})

        qss = menu.btn_add_tag.styleSheet()
        self.assertIn("#4a3d66", qss.lower())
        self.assertIn("#8e7cc3", qss.lower())
        self.assertIn("QPushButton:disabled", qss)
        self.assertFalse(menu.btn_add_tag.isEnabled())

        # Every brand accent token in the enabled/hover/pressed rules must be in _ACCENT_TONES
        # so Steempeg PRO automatically recolors the button.
        for token in ("#4a3d66", "#8e7cc3", "#5a4d76", "#3a324a", "#b29ae7", "#f0ecff"):
            self.assertIn(token, pa._ACCENT_TONES)

        menu.input_new_tag.setText("   ")
        self.assertFalse(menu.btn_add_tag.isEnabled())

        menu.input_new_tag.setText("Boss fight")
        self.assertTrue(menu.btn_add_tag.isEnabled())

        menu._create_tag()
        self.assertFalse(menu.btn_add_tag.isEnabled())
        menu.close()

    def test_clips_filter_menu_cache_invalidates_when_tags_change(self) -> None:
        from steempeg.ui.library.controller import LibraryMixin

        _ensure_qapp()
        store = LibraryTagStore()

        class _Host(LibraryMixin):
            def __init__(self, s: LibraryTagStore) -> None:
                self.tag_store = s
                self.clips_folders: list[str] = []
                self.saved_filter_state = None
                self.filter_menu = None
                self.ui = QTableWidget(0, 4)  # unused directly; table_clips below
                self.ui.table_clips = QTableWidget(0, 4)

            def _filter_menu_density(self):
                return None

        host = _Host(store)
        table = host.ui.table_clips
        table.setRowCount(1)
        g = QTableWidgetItem("Counter-Strike 2")
        g.setData(Qt.ItemDataRole.UserRole, "clip_cs2_01")
        table.setItem(0, 0, g)
        table.setItem(0, 1, QTableWidgetItem("Clip"))
        table.setItem(0, 2, QTableWidgetItem("2026-12-31 04:00:00"))
        table.setItem(0, 3, QTableWidgetItem("15s"))

        # 1) Pre-warm with 0 tags: Tags capsule is hidden.
        key_empty = host._filter_menu_data_key()
        menu0 = host._prepare_filter_menu()
        self.assertTrue(menu0._tags_capsule.isHidden())

        # 2) Create CS2 tag: cache key must change and new menu must show Tags capsule.
        tag = store.create_tag("CS2", "#f06565")
        key_created = host._filter_menu_data_key()
        self.assertNotEqual(key_empty, key_created)
        menu1 = host._prepare_filter_menu()
        self.assertIsNot(menu1, menu0)
        self.assertFalse(menu1._tags_capsule.isHidden())
        self.assertEqual(menu1.tags_layout.count(), 2)  # CS2 + Untagged
        self.assertIn("CS2", menu1.tags_layout.itemAt(0).widget().text())

        # 3) Rename, recolor, and assign tag to the clip: key changes on each mutation.
        store.rename_tag(tag.id, "CS2 Ranked")
        key_renamed = host._filter_menu_data_key()
        self.assertNotEqual(key_created, key_renamed)

        store.recolor_tag(tag.id, "#4cd97b")
        key_recolored = host._filter_menu_data_key()
        self.assertNotEqual(key_renamed, key_recolored)

        store.set_tag_on_items("clips", ["clip_cs2_01"], tag.id, True)
        key_assigned = host._filter_menu_data_key()
        self.assertNotEqual(key_recolored, key_assigned)

        menu2 = host._prepare_filter_menu()
        self.assertIsNot(menu2, menu1)
        self.assertFalse(menu2._tags_capsule.isHidden())
        self.assertIn("CS2 Ranked", menu2.tags_layout.itemAt(0).widget().text())

        # 4) Delete tag: cache invalidates and Tags capsule hides again.
        store.delete_tag(tag.id)
        key_deleted = host._filter_menu_data_key()
        self.assertNotEqual(key_assigned, key_deleted)
        menu3 = host._prepare_filter_menu()
        self.assertIsNot(menu3, menu2)
        self.assertTrue(menu3._tags_capsule.isHidden())

        for m in (menu0, menu1, menu2, menu3):
            m.close()


if __name__ == "__main__":
    unittest.main()
