"""Unit and offscreen Qt tests for Library Search and Notes across all three tabs."""
from __future__ import annotations

import os
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPointF, Qt  # noqa: E402
from PySide6.QtGui import QMouseEvent  # noqa: E402
from PySide6.QtWidgets import (  # noqa: E402
    QApplication,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QTableWidget,
    QTableWidgetItem,
)

from steempeg.core.library_tags import (  # noqa: E402
    MAX_NOTE_LENGTH,
    LibraryTagStore,
    parse_library_search_query,
)
from steempeg.infra import cache  # noqa: E402
from steempeg.ui import pro_appearance as pa  # noqa: E402
from steempeg.ui import ui_theme as ut  # noqa: E402
from steempeg.ui.library.grid_view import ClipCard  # noqa: E402
from steempeg.ui.library.note_menu import (  # noqa: E402
    NoteEditorPopup,
    _get_hover_card,
    hide_note_hover_card,
)
from steempeg.ui.library.screenshot_photo import ScreenshotPhoto  # noqa: E402
from steempeg.ui.library.search_menu import LibrarySearchPopup  # noqa: E402
from steempeg.ui.ui_density import COMFORT, COMPACT  # noqa: E402
from steempeg.ui.widgets.search_pill_button import SearchPillButton  # noqa: E402


def _ensure_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _mouse_move(widget, local_pos: QPointF) -> None:
    ev = QMouseEvent(
        QMouseEvent.Type.MouseMove,
        local_pos,
        QPointF(widget.mapToGlobal(local_pos.toPoint())),
        Qt.MouseButton.NoButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    widget.mouseMoveEvent(ev)


class LibraryNotesAndSearchCoreTests(unittest.TestCase):
    def test_notes_persistence_truncation_clear_and_backwards_compat(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "library_tags.json")
            # Legacy JSON without a "notes" section must load cleanly.
            cache.write_json(path, {"version": 1, "tags": [], "assignments": {"clips": {}}})
            store = LibraryTagStore(path)
            self.assertEqual(store.note_for_item("clips", "clip_1"), "")
            self.assertFalse(store.has_note("clips", "clip_1"))

            clip_a = r"D:\Steam\clips\clip_3513350_20261201_120000"
            clip_moved = r"E:\Archive\clips\CLIP_3513350_20261201_120000"
            ren_a = os.path.join(tmp, "export.mp4")
            shot_a = os.path.join(tmp, "shot.png")

            self.assertTrue(store.set_note_on_items("clips", [clip_a], "  Line 1\r\nLine 2  "))
            self.assertFalse(store.set_note_on_items("clips", [clip_moved], "Line 1\nLine 2"))
            self.assertEqual(store.note_for_item("clips", clip_moved), "Line 1\nLine 2")

            long_text = "x" * (MAX_NOTE_LENGTH + 40)
            self.assertTrue(store.set_note_on_items("rendered", [ren_a], long_text))
            self.assertEqual(len(store.note_for_item("rendered", ren_a)), MAX_NOTE_LENGTH)

            self.assertTrue(store.set_note_on_items("screenshots", [shot_a], "Nice view"))
            self.assertEqual(store.note_count_for_scope("clips", [clip_a, clip_moved, "clip_2"]), 1)
            self.assertEqual(store.note_count_for_scope("screenshots", [shot_a, "other.png"]), 1)

            reloaded = LibraryTagStore(path)
            self.assertEqual(reloaded.note_for_item("clips", clip_moved), "Line 1\nLine 2")
            self.assertEqual(len(reloaded.note_for_item("rendered", ren_a)), MAX_NOTE_LENGTH)
            self.assertEqual(reloaded.note_for_item("screenshots", shot_a), "Nice view")

            self.assertTrue(reloaded.clear_note_on_items("clips", [clip_moved]))
            self.assertFalse(reloaded.has_note("clips", clip_a))
            self.assertFalse(reloaded.clear_note_on_items("clips", [clip_a]))

    def test_search_query_parser_and_matching(self) -> None:
        parsed = parse_library_search_query(
            'miku tag:"boss fight" -tag:Private has:note "unclosed phrase'
        )
        self.assertEqual(parsed.include_tags, ("boss fight",))
        self.assertEqual(parsed.exclude_tags, ("private",))
        self.assertIs(parsed.require_note, True)
        self.assertIsNone(parsed.require_tagged)
        self.assertEqual(parsed.terms, ("miku", "unclosed phrase"))

        self.assertIs(parse_library_search_query("no:note").require_note, False)
        self.assertIs(parse_library_search_query("-has:note").require_note, False)
        self.assertIs(parse_library_search_query("is:untagged").require_tagged, False)
        self.assertIs(parse_library_search_query("has:tag").require_tagged, True)
        self.assertTrue(parse_library_search_query("   ").is_empty)

        store = LibraryTagStore()
        t_boss = store.create_tag("Boss Fight", "#f06565")
        t_priv = store.create_tag("Private", "#9aa4b2")

        store.set_tag_on_items("clips", ["clip_1"], t_boss.id, True)
        store.set_note_on_items("clips", ["clip_1"], "Report ID #421")

        store.set_tag_on_items("clips", ["clip_2"], t_priv.id, True)

        # Match across title, extra_texts (filename), tag name, and note text.
        self.assertTrue(
            store.item_matches_search(
                "clips", "clip_1", "wuthering", title="Wuthering Waves", extra_texts=["clip_1"]
            )
        )
        self.assertTrue(
            store.item_matches_search("clips", "clip_1", "421", title="WuWa")
        )
        self.assertTrue(
            store.item_matches_search("clips", "clip_1", "boss", title="WuWa")
        )
        self.assertTrue(
            store.item_matches_search(
                "clips", "clip_1", "clip_1", title="WuWa", extra_texts=["clip_1"]
            )
        )
        self.assertTrue(
            store.item_matches_search(
                "clips", "clip_1", 'tag:"boss fight" -tag:private has:note', title="WuWa"
            )
        )
        self.assertFalse(
            store.item_matches_search("clips", "clip_2", "-tag:private", title="WuWa")
        )
        self.assertTrue(
            store.item_matches_search("clips", "clip_2", "-has:note has:tag", title="WuWa")
        )
        self.assertTrue(
            store.item_matches_search("clips", "clip_3", "is:untagged no:note", title="WuWa")
        )
        self.assertFalse(
            store.item_matches_search("clips", "clip_1", "is:untagged", title="WuWa")
        )


class SearchAndNotesWidgetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        _ensure_qapp()

    def tearDown(self) -> None:
        hide_note_hover_card()

    def test_search_pill_button_styles_and_themes(self) -> None:
        pill = SearchPillButton()
        self.assertEqual(pill.objectName(), "SearchPillHost")
        self.assertEqual(pill.toolTip(), "Search (Ctrl+F)")
        self.assertTrue(pill._badge.isHidden())

        prev_theme = ut.get_ui_theme()
        try:
            ut.apply_palette(ut.UI_THEME_TRUE_DARK)
            pill.apply_density(COMPACT)
            pill.set_search_active(False)
            self.assertNotIn("#4a3d66", pill._btn.styleSheet().lower())

            pill.set_search_active(True, "has:note")
            qss = pill._btn.styleSheet().lower()
            self.assertIn("#4a3d66", qss)
            self.assertIn("#8e7cc3", qss)
            self.assertIn('has:note', pill.toolTip())
            pill.set_active_count(5)
            self.assertTrue(pill._badge.isHidden())

            for token in ("#4a3d66", "#8e7cc3", "#5a4d76", "#3a324a", "#b29ae7", "#f0ecff"):
                self.assertIn(token, pa._ACCENT_TONES)

            ut.apply_palette(ut.UI_THEME_DEFAULT)
            pill.apply_density(COMFORT)
        finally:
            ut.apply_palette(prev_theme)

    def test_search_popup_emit_clear_and_counts(self) -> None:
        popup = LibrarySearchPopup()
        emitted: list[str] = []
        popup.query_changed.connect(emitted.append)
        popup.set_scope_state("clips", "", 16, 16)
        self.assertIn("Tip:", popup.lbl_status.text())
        self.assertTrue(popup.btn_clear.isHidden())

        popup.input_search.setText("miku")
        popup._on_text_edited("miku")
        self.assertFalse(popup.btn_clear.isHidden())
        popup._emit_immediate()
        self.assertEqual(emitted[-1], "miku")

        popup.update_match_count("clips", 3, 16)
        self.assertEqual(popup.lbl_status.text(), "3 of 16 clips")
        popup.update_match_count("rendered", 0, 5)
        self.assertEqual(popup.lbl_status.text(), "No matching videos")

        popup.btn_clear.click()
        self.assertEqual(popup.input_search.text(), "")
        self.assertTrue(popup.btn_clear.isHidden())
        self.assertEqual(emitted[-1], "")
        self.assertIn("Tip:", popup.lbl_status.text())
        popup.close()

    def test_note_editor_popup_save_clear_and_limit(self) -> None:
        editor = NoteEditorPopup()
        saved: list[str] = []
        editor.note_saved.connect(saved.append)

        editor.open_for("clip_demo", "")
        self.assertTrue(editor.btn_clear.isHidden())
        self.assertFalse(editor.btn_save.isEnabled())

        editor.editor.setPlainText("A" * (MAX_NOTE_LENGTH + 25))
        self.assertEqual(len(editor.editor.toPlainText()), MAX_NOTE_LENGTH)
        self.assertTrue(editor.btn_save.isEnabled())
        self.assertEqual(editor.lbl_chars.text(), f"{MAX_NOTE_LENGTH} / {MAX_NOTE_LENGTH}")

        editor.btn_save.click()
        self.assertEqual(len(saved), 1)
        self.assertEqual(len(saved[0]), MAX_NOTE_LENGTH)

        editor.open_for("clip_demo", "Existing note")
        self.assertFalse(editor.btn_clear.isHidden())
        self.assertFalse(editor.btn_save.isEnabled())
        editor.btn_clear.click()
        self.assertEqual(saved[-1], "")
        editor.close()

    def test_clip_card_note_badge_queue_shift_and_hover_card(self) -> None:
        for size in ("big", "medium", "small"):
            card = ClipCard(
                "Hatsune Miku",
                "11 May 2026\n02:38 PM • 2m 23s",
                "CLIP",
                "",
                "",
                0,
                card_size=size,
            )
            card.show()
            self.assertTrue(card.note_badge_label.isHidden())
            card.set_note("Great combo here")
            self.assertFalse(card.note_badge_label.isHidden())
            self.assertTrue(card.hasMouseTracking())
            self.assertEqual(card.toolTip(), "")
            self.assertIn("Note: Great combo here", card._info_tip)

            base_x = card.note_badge_label.x()
            card.set_queue_badge(1, "#ffcc00")
            self.assertGreater(card.note_badge_label.x(), base_x)
            card.set_queue_badge(None)
            self.assertEqual(card.note_badge_label.x(), base_x)

            # Hovering the note badge shows the themed NoteHoverCard without focus steal.
            badge_center = QPointF(card.note_badge_label.geometry().center())
            card_pos = QPointF(card.thumb_label.mapTo(card, badge_center.toPoint()))
            _mouse_move(card, card_pos)
            hover_card = _get_hover_card()
            self.assertTrue(hover_card.isVisible())
            self.assertEqual(hover_card._body.text(), "Great combo here")

            # Moving away hides the hover card.
            _mouse_move(card, QPointF(card.width() - 4, 4))
            self.assertFalse(hover_card.isVisible())
            card.close()

    def test_screenshot_photo_note_badge_and_hover_card(self) -> None:
        for size in ("big", "medium", "small"):
            photo = ScreenshotPhoto(
                "",
                title="Wuthering Waves",
                subtitle="Steam · 27 Oct",
                card_size=size,
                tags=[("Favorite", "#b29ae7")],
                note="Golden hour",
            )
            photo.show()
            self.assertEqual(photo.note(), "Golden hour")
            self.assertIn("Tags: Favorite", photo.toolTip())
            self.assertIn("Note: Golden hour", photo.toolTip())
            photo.grab()

            _mouse_move(photo, photo._note_badge_rect().center())
            hover_card = _get_hover_card()
            self.assertTrue(hover_card.isVisible())
            self.assertEqual(hover_card._body.text(), "Golden hour")

            _mouse_move(photo, QPointF(photo.width() - 4, 4))
            self.assertFalse(hover_card.isVisible())
            photo.close()

    def test_context_menu_note_action_and_tab_search_integration(self) -> None:
        from steempeg.ui.library.controller import LibraryMixin
        from steempeg.ui.library.rendered_library import (
            RenderedLibraryMixin,
            _RENDERED_GAME_FILTER_ROLE,
            _RENDERED_TYPE_FILTER_ROLE,
            _SHOT_GAME_ROLE,
            _SHOT_SOURCE_ROLE,
        )

        store = LibraryTagStore()
        store.set_note_on_items("clips", ["clip_1"], "Saved clip note")
        store.set_note_on_items("rendered", ["v1.mp4"], "Youtube cut")
        store.set_note_on_items("screenshots", ["s1.png"], "Desktop wallpaper")

        class _DummyUI:
            def __init__(self) -> None:
                self.table_clips = QTableWidget(2, 4)

        class _Host(RenderedLibraryMixin, LibraryMixin):
            def __init__(self, s: LibraryTagStore) -> None:
                self.tag_store = s
                self.ui = _DummyUI()
                self.table_rendered = QTableWidget(2, 4)
                self.grid_screenshots = QListWidget()
                self._rendered_filter_games = None
                self._rendered_filter_types = None
                self._rendered_filter_tags = None
                self._screenshots_filter_games = None
                self._screenshots_filter_folders = None
                self._screenshots_filter_tags = None
                self._library_panel_mode = "clips"
                self.clips_folders = []

            def _resolve_screenshot_row_identity(self, game, aid, source="steempeg"):
                return (game, aid)

        host = _Host(store)

        # Context menu labels reflect whether a single item already has a note.
        m1 = QMenu()
        host._populate_note_menu_action(m1, "clips", ["clip_1"])
        self.assertEqual(m1.actions()[0].text(), "📝 Edit Note…")
        m2 = QMenu()
        host._populate_note_menu_action(m2, "clips", ["clip_2"])
        self.assertEqual(m2.actions()[0].text(), "📝 Add Note…")

        # Seed clips, rendered, screenshots tables/grid.
        for r, (game, cp) in enumerate([("Hatsune Miku", "clip_1"), ("WuWa", "clip_2")]):
            gi = QTableWidgetItem(game)
            gi.setData(Qt.ItemDataRole.UserRole, cp)
            host.ui.table_clips.setItem(r, 0, gi)

        for r, (game, fp) in enumerate([("Hatsune Miku", "v1.mp4"), ("WuWa", "v2.mp4")]):
            ni = QTableWidgetItem(game)
            ni.setData(Qt.ItemDataRole.UserRole, fp)
            ni.setData(_RENDERED_GAME_FILTER_ROLE, game)
            ti = QTableWidgetItem("MP4")
            ti.setData(_RENDERED_TYPE_FILTER_ROLE, "MP4")
            host.table_rendered.setItem(r, 0, ni)
            host.table_rendered.setItem(r, 1, ti)

        for game, sp in [("Hatsune Miku", "s1.png"), ("WuWa", "s2.png")]:
            it = QListWidgetItem()
            it.setData(Qt.ItemDataRole.UserRole, sp)
            it.setData(_SHOT_GAME_ROLE, game)
            it.setData(_SHOT_SOURCE_ROLE, "steempeg")
            host.grid_screenshots.addItem(it)

        host._ensure_library_search_queries()["clips"] = "has:note"
        self.assertTrue(host._clip_row_matches_search(0))
        self.assertFalse(host._clip_row_matches_search(1))

        host._ensure_library_search_queries()["rendered"] = "youtube"
        self.assertFalse(host._row_hidden_by_rendered_filters("Hatsune Miku", "MP4", "v1.mp4"))
        self.assertTrue(host._row_hidden_by_rendered_filters("WuWa", "MP4", "v2.mp4"))

        host._ensure_library_search_queries()["screenshots"] = "wallpaper"
        self.assertFalse(host._row_hidden_by_screenshots_filters("Hatsune Miku", "steempeg", "s1.png"))
        self.assertTrue(host._row_hidden_by_screenshots_filters("WuWa", "steempeg", "s2.png"))


if __name__ == "__main__":
    unittest.main()
