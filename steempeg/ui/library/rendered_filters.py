"""Filter popup for the rendered media library (games + file types only)."""
from steempeg.ui import design_tokens as tok
from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steempeg.core.library_tags import UNTAGGED_FILTER_KEY
from steempeg.ui.library.filter_pill_paint import PillPaintDragMixin
from steempeg.ui.widgets import FlowLayout
from steempeg.ui.widgets.tags_pill_button import build_tag_dot_icon


class RenderedFilterMenu(PillPaintDragMixin, QWidget):
    """Rendered filter — Games sits like Type (no scroll padding)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Popup | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedWidth(460)

        self.app = None
        self._game_buttons: dict[str, QPushButton] = {}
        self._type_buttons: dict[str, QPushButton] = {}
        self._tag_buttons: dict[str, QPushButton] = {}

        self.container = QFrame(self)
        self.container.setObjectName("MainFilterContainer")
        self.container.setStyleSheet("""
            QFrame#MainFilterContainer {
                background-color: #252525;
                border: 1px solid #3d3d3d;
                border-radius: 16px;
            }
        """)
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.addWidget(self.container)

        layout = QVBoxLayout(self.container)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(12)

        def create_category_capsule(title_text, content_widget):
            capsule = QFrame()
            capsule.setObjectName("CategoryCapsule")
            capsule.setStyleSheet("""
                QFrame#CategoryCapsule {
                    background-color: #2d2d2d;
                    border: 1px solid #383838;
                    border-radius: 14px;
                }
                QLabel#CategoryTitle {
                    color: #cccccc;
                    border: none;
                    background: transparent;
                    font-size: 13px;
                    font-weight: bold;
                    font-family: {tok.FONT_APP};
                }
            """)
            cap_layout = QVBoxLayout(capsule)
            cap_layout.setContentsMargins(12, 12, 12, 12)
            cap_layout.setSpacing(8)
            title_lbl = QLabel(title_text)
            title_lbl.setObjectName("CategoryTitle")
            cap_layout.addWidget(title_lbl, 0)
            cap_layout.addWidget(content_widget, 0)
            return capsule

        # Games = same structure as Type (FlowLayout directly in capsule).
        self.games_container = QWidget()
        self.games_container.setStyleSheet("background: transparent;")
        self.games_container.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.games_layout = FlowLayout()
        self.games_container.setLayout(self.games_layout)
        layout.addWidget(create_category_capsule("🎮 Games:", self.games_container), 0)

        self.types_container = QWidget()
        self.types_container.setStyleSheet("background: transparent;")
        self.types_container.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.types_layout = FlowLayout()
        self.types_container.setLayout(self.types_layout)
        layout.addWidget(create_category_capsule("📂 Type:", self.types_container), 0)

        self.tags_container = QWidget()
        self.tags_container.setStyleSheet("background: transparent;")
        self.tags_container.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed
        )
        self.tags_layout = FlowLayout()
        self.tags_container.setLayout(self.tags_layout)
        self._tags_capsule = create_category_capsule("🏷️ Tags:", self.tags_container)
        self._tags_capsule.hide()
        layout.addWidget(self._tags_capsule, 0)

        self._init_pill_paint_drag()
        self._register_pill_paint_zone(
            self.games_container, self.games_layout, self._update_apply_label
        )
        self._register_pill_paint_zone(
            self.types_container, self.types_layout, self._update_apply_label
        )
        self._register_pill_paint_zone(
            self.tags_container, self.tags_layout, self._update_apply_label
        )

        bottom_layout = QHBoxLayout()
        bottom_layout.setContentsMargins(0, 10, 0, 0)

        unified_table_style = """
            QPushButton { 
                background-color: #383838; 
                color: #ffffff; 
                border: 2px solid #444444; 
                border-radius: 14px; 
                font-family: <<FONT>>;
                font-weight: bold; 
                font-size: 13px; 
                padding: 4px 12px; 
                min-height: 24px; 
            }
            QPushButton:hover { background-color: #404040; border: 2px solid #6b5a8e; }
            QPushButton:pressed { background-color: #3a324a; border: 2px solid #b29ae7; }
            QPushButton:disabled { background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }
            QPushButton::menu-indicator { image: none; }
        """.replace("<<FONT>>", tok.FONT_APP)
        clear_style = unified_table_style.replace(
            "color: #ffffff;", "color: #ff7777;"
        ).replace("#6b5a8e", "#e05555").replace("#b29ae7", "#ff7777")

        self.btn_clear = QPushButton("🗑 Clear")
        self.btn_clear.setCursor(Qt.PointingHandCursor)
        self.btn_clear.setStyleSheet(clear_style)
        self.btn_clear.clicked.connect(self._clear_all)

        self.btn_apply = QPushButton("Apply Filters (0)")
        self.btn_apply.setCursor(Qt.PointingHandCursor)
        self.btn_apply.setStyleSheet(unified_table_style)
        self.btn_apply.clicked.connect(self._apply)

        bottom_layout.addWidget(self.btn_clear)
        bottom_layout.addWidget(self.btn_apply)
        layout.addLayout(bottom_layout)

        self._outer_layout = main_layout
        self._inner_layout = layout
        self._bottom_layout = bottom_layout

    def eventFilter(self, source, event):  # noqa: N802
        if self._try_handle_pill_paint_filter(source, event):
            return True
        return super().eventFilter(source, event)

    def apply_density(self, dense) -> None:
        """Shrink popup chrome for Deck / ultra-narrow windows; re-tint for UI theme."""
        from steempeg.ui import ui_theme as ut

        compact = bool(getattr(dense, "compact", False))
        width = 340 if compact else 460
        self.setFixedWidth(width)

        font = 11 if compact else 13
        pad_v = 2 if compact else 4
        pad_h = 8 if compact else 12
        min_h = 18 if compact else 24
        radius = 8 if compact else 10
        border = 1 if compact else 2
        outer_m = 6 if compact else 10
        inner_m = 8 if compact else 16
        gap = 6 if compact else 12
        cap_m = 8 if compact else 12
        title_font = 11 if compact else 13
        pill_r = 10 if compact else 14

        if getattr(self, "_outer_layout", None) is not None:
            self._outer_layout.setContentsMargins(outer_m, outer_m, outer_m, outer_m)
        if getattr(self, "_inner_layout", None) is not None:
            self._inner_layout.setContentsMargins(inner_m, inner_m, inner_m, inner_m)
            self._inner_layout.setSpacing(gap)
        if getattr(self, "_bottom_layout", None) is not None:
            self._bottom_layout.setContentsMargins(0, 6 if compact else 10, 0, 0)

        ut.set_stylesheet_if_changed(
            self.container, ut.filter_menu_container_stylesheet(radius=pill_r + 2)
        )
        cap_qss = ut.filter_menu_capsule_stylesheet(radius=pill_r, title_font=title_font)
        for capsule in self.findChildren(QFrame, "CategoryCapsule"):
            ut.set_stylesheet_if_changed(capsule, cap_qss)
            lay = capsule.layout()
            if lay is not None:
                lay.setContentsMargins(cap_m, cap_m, cap_m, cap_m)
                lay.setSpacing(4 if compact else 8)

        self._PILL_BTN_STYLE = ut.filter_chip_button_stylesheet(
            font=font,
            pad_v=pad_v,
            pad_h=pad_h,
            min_h=min_h,
            radius=radius,
            border=border,
        )
        for btn in self.findChildren(QPushButton):
            if btn in (self.btn_clear, self.btn_apply):
                continue
            if btn.isCheckable():
                ut.set_stylesheet_if_changed(btn, self._PILL_BTN_STYLE)

        unified = ut.filter_action_button_stylesheet(
            font=font,
            pad_v=pad_v,
            pad_h=pad_h,
            min_h=min_h,
            radius=radius + 2,
            border=border,
        )
        clear_style = (
            unified.replace("color: #ffffff;", "color: #ff7777;")
            .replace("#6b5a8e", "#e05555")
            .replace("#b29ae7", "#ff7777")
        )
        ut.set_stylesheet_if_changed(self.btn_clear, clear_style)
        ut.set_stylesheet_if_changed(self.btn_apply, unified)

    _PILL_BTN_STYLE = """
        QPushButton {
            background-color: #383838;
            color: #aaaaaa;
            border: 2px solid #444444;
            border-radius: 10px;
            font-family: <<FONT>>;
            font-weight: bold;
            font-size: 13px;
            padding: 4px 12px;
            min-height: 24px;
        }
        QPushButton:hover {
            background-color: #404040;
            color: #ffffff;
            border: 2px solid #555555;
        }
        QPushButton:checked {
            background-color: #404040;
            color: #ffffff;
            border: 2px solid #6b5a8e;
        }
        QPushButton:checked:hover {
            background-color: #3a324a;
            border: 2px solid #b29ae7;
        }
    """.replace("<<FONT>>", tok.FONT_APP)

    def _flow_inner_width(self) -> int:
        # popup − outer inset − container margins − capsule margins
        return max(120, self.width() - 10 * 2 - 16 * 2 - 12 * 2)

    def _tighten_flow_sections(self) -> None:
        """Lock Games/Type/Tags height to real wrapped pill rows (no stretch gaps)."""
        width = self._flow_inner_width()
        for container, flow in (
            (self.games_container, self.games_layout),
            (self.types_container, self.types_layout),
            (self.tags_container, self.tags_layout),
        ):
            if container is self.tags_container and self._tags_capsule.isHidden():
                continue
            h = max(1, int(flow.heightForWidth(width)))
            container.setFixedHeight(h)
        self.adjustSize()

    def set_content_max_height(self, max_px: int) -> None:
        _ = max_px
        self._tighten_flow_sections()

    def gather_statistics(self, app_window):
        from steempeg.ui.library.rendered_library import (
            _RENDERED_GAME_FILTER_ROLE,
            _RENDERED_TYPE_FILTER_ROLE,
        )

        self.app = app_window
        table = app_window.table_rendered

        unique_games: dict[str, object] = {}
        unique_types: set[str] = set()
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            type_item = table.item(row, 1)
            if name_item:
                gname = name_item.data(_RENDERED_GAME_FILTER_ROLE) or "Unknown"
                if gname not in unique_games:
                    unique_games[gname] = name_item.icon()
            if type_item:
                tlabel = type_item.data(_RENDERED_TYPE_FILTER_ROLE)
                if tlabel:
                    unique_types.add(str(tlabel))

        self._drop_pill_layout_buttons(self.games_layout)
        while self.games_layout.count():
            item = self.games_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._game_buttons.clear()

        saved_games = getattr(app_window, "_rendered_filter_games", None)
        for name, icon in sorted(unique_games.items(), key=lambda kv: kv[0].lower()):
            short_name = name[:14] + "..." if len(name) > 14 else name
            btn = QPushButton(icon, f" {short_name}")
            btn.setCheckable(True)
            if saved_games is None:
                btn.setChecked(True)
            else:
                btn.setChecked(name in saved_games)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(self._PILL_BTN_STYLE)
            btn.setProperty("raw_name", name)
            btn.clicked.connect(self._update_apply_label)
            self._wire_pill_paint_button(btn)
            self.games_layout.addWidget(btn)
            self._game_buttons[name] = btn

        self._drop_pill_layout_buttons(self.types_layout)
        while self.types_layout.count():
            item = self.types_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._type_buttons.clear()

        saved_types = getattr(app_window, "_rendered_filter_types", None)
        for type_label in sorted(unique_types):
            btn = QPushButton(f"🎬 {type_label}")
            btn.setCheckable(True)
            if saved_types is None:
                btn.setChecked(True)
            else:
                btn.setChecked(type_label in saved_types)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(self._PILL_BTN_STYLE)
            btn.setProperty("raw_type", type_label)
            btn.clicked.connect(self._update_apply_label)
            self._wire_pill_paint_button(btn)
            self.types_layout.addWidget(btn)
            self._type_buttons[type_label] = btn

        self._drop_pill_layout_buttons(self.tags_layout)
        while self.tags_layout.count():
            item = self.tags_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._tag_buttons.clear()

        store = getattr(app_window, "tag_store", None)
        tags = store.list_tags() if store is not None else []
        if tags:
            saved_tags = getattr(app_window, "_rendered_filter_tags", None)
            for tag in tags:
                btn = QPushButton(build_tag_dot_icon(tag.color, 12), f" {tag.name}")
                btn.setIconSize(QSize(12, 12))
                btn.setCheckable(True)
                btn.setChecked(True if saved_tags is None else tag.id in saved_tags)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setStyleSheet(self._PILL_BTN_STYLE)
                btn.setProperty("tag_id", tag.id)
                btn.clicked.connect(self._update_apply_label)
                self._wire_pill_paint_button(btn)
                self.tags_layout.addWidget(btn)
                self._tag_buttons[tag.id] = btn
            untagged_btn = QPushButton("Untagged")
            untagged_btn.setCheckable(True)
            untagged_btn.setChecked(
                True if saved_tags is None else UNTAGGED_FILTER_KEY in saved_tags
            )
            untagged_btn.setCursor(Qt.PointingHandCursor)
            untagged_btn.setStyleSheet(self._PILL_BTN_STYLE)
            untagged_btn.setProperty("tag_id", UNTAGGED_FILTER_KEY)
            untagged_btn.clicked.connect(self._update_apply_label)
            self._wire_pill_paint_button(untagged_btn)
            self.tags_layout.addWidget(untagged_btn)
            self._tag_buttons[UNTAGGED_FILTER_KEY] = untagged_btn
            self._tags_capsule.show()
        else:
            self._tags_capsule.hide()

        self._update_apply_label()
        self._tighten_flow_sections()

    def _selected_games(self) -> set[str] | None:
        if not self._game_buttons:
            return None
        selected = {n for n, b in self._game_buttons.items() if b.isChecked()}
        if len(selected) == len(self._game_buttons):
            return None
        return selected

    def _selected_types(self) -> set[str] | None:
        if not self._type_buttons:
            return None
        selected = {t for t, b in self._type_buttons.items() if b.isChecked()}
        if len(selected) == len(self._type_buttons):
            return None
        return selected

    def _selected_tags(self) -> set[str] | None:
        if not self._tag_buttons:
            return None
        selected = {tid for tid, b in self._tag_buttons.items() if b.isChecked()}
        if len(selected) == len(self._tag_buttons):
            return None
        return selected

    def _live_match_count(self) -> int:
        if not self.app:
            return 0
        games = self._selected_games()
        types = self._selected_types()
        tags = self._selected_tags()
        tag_store = getattr(self.app, "tag_store", None)
        from steempeg.ui.library.rendered_library import (
            _RENDERED_GAME_FILTER_ROLE,
            _RENDERED_TYPE_FILTER_ROLE,
        )
        count = 0
        table = self.app.table_rendered
        for row in range(table.rowCount()):
            name_item = table.item(row, 0)
            type_item = table.item(row, 1)
            gname = name_item.data(_RENDERED_GAME_FILTER_ROLE) if name_item else "Unknown"
            tlabel = type_item.data(_RENDERED_TYPE_FILTER_ROLE) if type_item else ""
            if games is not None and gname not in games:
                continue
            if types is not None and tlabel not in types:
                continue
            if tags is not None and tag_store is not None:
                fpath = str(name_item.data(Qt.ItemDataRole.UserRole) or "") if name_item else ""
                if not tag_store.item_matches_tag_filter("rendered", fpath, tags):
                    continue
            count += 1
        return count

    def _update_apply_label(self):
        self.btn_apply.setText(f"Apply Filters ({self._live_match_count()})")

    def _clear_all(self):
        for btn in self._game_buttons.values():
            btn.setChecked(True)
        for btn in self._type_buttons.values():
            btn.setChecked(True)
        for btn in self._tag_buttons.values():
            btn.setChecked(True)
        self._update_apply_label()
        if not self.app:
            return
        # Match Clips Clear: apply immediately and wipe persisted filter memory.
        self.app._rendered_filter_games = None
        self.app._rendered_filter_types = None
        self.app._rendered_filter_tags = None
        self.app._apply_rendered_filters()
        if hasattr(self.app, "_persist_library_filter_memory"):
            self.app._persist_library_filter_memory()
        self.hide()
        if hasattr(self.app, "sync_filter_pill_badge"):
            self.app.sync_filter_pill_badge()

    def _apply(self):
        if not self.app:
            return
        self.app._rendered_filter_games = self._selected_games()
        self.app._rendered_filter_types = self._selected_types()
        self.app._rendered_filter_tags = self._selected_tags()
        self.app._apply_rendered_filters()
        if hasattr(self.app, "_persist_library_filter_memory"):
            self.app._persist_library_filter_memory()
        self.hide()
        if hasattr(self.app, "sync_filter_pill_badge"):
            self.app.sync_filter_pill_badge()
