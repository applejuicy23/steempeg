"""Build the Clips Manager table, toolbar capsules, sorting, search/tags/filters, and refresh controls."""
from __future__ import annotations

import os
from steempeg.ui import design_tokens as tok
from steempeg.ui.library.filters import FilterMenu
from steempeg.ui.render_controller import RenderSettingsInputFilter
from steempeg.ui.widgets.combo_chrome import (
    apply_dark_combo_popup,
    compact_combo_stylesheet,
    install_wide_contents_combo_popup,
    settings_panel_stylesheet,
)
import logging
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QApplication
from PySide6.QtWidgets import QHeaderView, QAbstractItemView
from PySide6.QtGui import QIcon
from steempeg.ui.widgets import ElidedLabel, FilterPillButton, SearchPillButton, TagsPillButton
from steempeg.ui.shell_helpers import (
    _launch_splash_progress,
    _seal_offscreen,
    _unseal_offscreen,
    get_resource_path,
)


def build_library_shell(self) -> None:
    """Configure library table, grid, top pills, tabs, sorting, and refresh chrome."""
    if hasattr(self.ui, 'table_clips'):
        self.ui.table_clips.setColumnCount(4)
        # 1. CHANGE THE ORDER OF HEADINGS
        self.ui.table_clips.setHorizontalHeaderLabels(["Game Name", "Type", "Date", "Time"])
        self.ui.table_clips.setIconSize(QSize(16, 16))

        self.ui.table_clips.setFocusPolicy(Qt.NoFocus)
        self.ui.table_clips.viewport().setFocusPolicy(Qt.NoFocus)

        # GUI TABLE
        self.ui.table_clips.setStyleSheet(f"""
            QTableWidget {{ 
                background: transparent; 
                border: none; 
                outline: none; 
            }}
            QTableWidget::item {{ 
                padding: 4px 12px; 
                border-bottom: 1px solid #282828; 
                color: #e0e0e0; 
                font-family: {tok.FONT_APP};
                font-size: 13px;
                font-weight: 600; 
            }}
            QTableWidget::item:hover {{ 
                background-color: #303030; 
            }}
            QTableWidget::item:selected {{ 
                background-color: #3a2e54; 
                color: #ffffff; 
            }}


            QHeaderView {{
                background-color: transparent;
                border: none;
            }}
            QHeaderView::section {{
                background-color: #2a2a2a; 
                color: #999999;
                padding: 6px 14px;
                border: 1px solid #353535; 
                border-radius: 12px;
                margin-right: 6px; 
                margin-bottom: 6px; 
                font-size: 12px;
                font-weight: bold;
            }}
            QHeaderView::section:hover {{
                background-color: #353535;
                color: #ffffff;
                border: 1px solid #555555;
            }}
            QHeaderView::section:checked, QHeaderView::section:pressed {{
                background-color: #3a2e54; 
                color: #b29ae7;
                border: 1px solid #6b5a8e;
            }}
            QHeaderView::up-arrow, QHeaderView::down-arrow {{
                width: 0px; height: 0px;
            }}
        """)
        self.ui.table_clips.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.ui.table_clips.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.ui.table_clips.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.ui.table_clips.setShowGrid(False)
        self.ui.table_clips.verticalHeader().setVisible(False)
        # CustomContextMenu policy suppresses the native menu; the actual menu is
        # shown from the right-press eventFilter (lifecycle.py) so selection never
        # changes. Connecting customContextMenuRequested too would open a 2nd menu.
        self.ui.table_clips.setContextMenuPolicy(Qt.CustomContextMenu)
        # 2. ADJUST THE WIDTH
        header = self.ui.table_clips.horizontalHeader()

        header.setStretchLastSection(False)
        header.setMinimumSectionSize(40) # Allow shrinking the 'Game Name' column to the size of a single icon!
        self.ui.table_clips.setMinimumWidth(80) # Allow the splitter to collapse the entire table to zero!

        # 1. KILLING UGLY LINE BREAKS
        self.ui.table_clips.setWordWrap(False) # Text will never jump to the second line again!
        self.ui.table_clips.setTextElideMode(Qt.ElideRight) # Replace the truncated segment with aesthetic "..."

        self.ui.table_clips.verticalHeader().setSectionResizeMode(QHeaderView.Fixed) 
        self.ui.table_clips.verticalHeader().setDefaultSectionSize(48)


        # 2. Enter Bold Text
        from steempeg.ui.design_tokens import ui_qfont
        from PySide6.QtGui import QFont

        custom_font = ui_qfont(10, weight=QFont.Weight.DemiBold)
        self.ui.table_clips.setFont(custom_font)

        header.setSectionResizeMode(0, QHeaderView.Stretch)         
        header.setSectionResizeMode(1, QHeaderView.Interactive) # Switch to Interactive so they don't jump around when compressed.
        header.setSectionResizeMode(2, QHeaderView.Interactive) 
        header.setSectionResizeMode(3, QHeaderView.Interactive) 

        # Set the ideal width for the right columns
        self.ui.table_clips.setColumnWidth(1, 80)  # Type
        self.ui.table_clips.setColumnWidth(2, 130) # Date
        self.ui.table_clips.setColumnWidth(3, 100) # Duration

        # Paint ClipCard / list selection first; defer slow clip open to next tick.
        self.ui.table_clips.itemSelectionChanged.connect(self.sync_grid_from_table_selection)
        self.ui.table_clips.itemSelectionChanged.connect(self._schedule_clips_selection_preview)
        # Re-clicking the already-selected row does not fire selectionChanged —
        # still reopen so the card spinner / player switch has something to do.
        self.ui.table_clips.itemClicked.connect(self._on_clips_table_item_clicked)
        if hasattr(self, "update_clip_health_button"):
            self.ui.table_clips.itemSelectionChanged.connect(self.update_clip_health_button)
        if hasattr(self.ui, 'table_clips'):
            from PySide6.QtCore import QTimer 
            self.ui.table_clips.horizontalHeader().sortIndicatorChanged.connect(
                # Give the table 50 milliseconds to physically finish sorting the rows!
                lambda *args: QTimer.singleShot(50, self.build_netflix_grid) if hasattr(self, 'build_netflix_grid') else None
            )
            # Disable clicking on column headers - custom sorting via combo_sort is used instead
            self.ui.table_clips.horizontalHeader().setSectionsClickable(False)

        # --- SMART RIGHT-CLICK (NO ROW SELECTION) ---
        self.ui.table_clips.viewport().installEventFilter(self)
        self.ui.table_clips.installEventFilter(self)

        # Attaching an event listener to the main window
        self.ui.installEventFilter(self)

        QApplication.instance().aboutToQuit.connect(self.on_app_exit)

        import PySide6.QtWidgets as qtw
        import PySide6.QtCore as qtc

        #1: Hiding the old, ugly text from Qt Designer
        if hasattr(self.ui, 'label_13'):
            self.ui.label_13.hide()
            target_layout = self.ui.label_13.parentWidget().layout()
            insert_idx = target_layout.indexOf(self.ui.label_13)
        else:
            target_layout = self.ui.right_panel.layout()
            insert_idx = 0

        cm_row = qtw.QHBoxLayout()
        cm_row.setContentsMargins(0, 2, 0, 4)
        cm_row.setSpacing(8)

        # Legacy title pill (unused — tabs replaced it). Keep orphaned & hidden.
        self.mega_top_pill = qtw.QFrame()
        self.mega_top_pill.setObjectName("deprecatedLibraryPill")
        self.mega_top_pill.hide()
        self.mega_top_pill.setStyleSheet("""
            QFrame {
                background-color: #2d2d2d;
                border: 1px solid #353535;
                border-radius: 16px; 
            }
        """)

        # Layer inside our tablet
        pill_layout = qtw.QHBoxLayout(self.mega_top_pill)
        pill_layout.setContentsMargins(24, 8, 24, 8) 

        # Only Folder Icon + Text
        self.lbl_cm = qtw.QLabel("📁 Clips Manager")
        self.lbl_cm.setStyleSheet("color: #ffffff; font-weight: bold; font-size: 14px; border: none; background: transparent;")

        # Put the text into the tablet
        pill_layout.addWidget(self.lbl_cm)

        # 3. Tab row (Clips Manager + add-panel +) replaces the single centered pill
        self.setup_library_tab_bar(cm_row)

        # 1. MEGA-CAPSULE (All elements within a single floating island)
        # Container for external padding
        top_bar_layout = qtw.QHBoxLayout()
        top_bar_layout.setContentsMargins(12, 0, 12, 0)
        self._left_toolbar_outer = top_bar_layout

        mega_top_pill = qtw.QFrame()
        self.library_toolbar_pill = mega_top_pill
        mega_top_pill.setObjectName("libraryToolbarPill")
        from steempeg.ui.ui_density import (
            COMFORT as _DENSITY_COMFORT,
            toolbar_mega_pill_style,
        )
        from steempeg.ui.layout_defaults import (
            LIBRARY_FOOTER_GAP,
            LIBRARY_TAB_TO_TOOLBAR_SPACING,
        )
        from steempeg.ui.library.card_sizes import DEFAULT_LIBRARY_CARD_SIZE
        from steempeg.ui.settings_prefs import load_library_allow_list_view
        from steempeg.ui.widgets.card_size_chrome import CardSizeChrome

        mega_top_pill.setStyleSheet(
            toolbar_mega_pill_style(_DENSITY_COMFORT, object_name="libraryToolbarPill")
        )

        top_pill_layout = qtw.QHBoxLayout(mega_top_pill)
        top_pill_layout.setContentsMargins(16, 6, 16, 6)  # Capsule Internal Padding
        # Match Render Queue Size-plug spacing (Size · track · count).
        top_pill_layout.setSpacing(8)
        self._top_pill_layout = top_pill_layout

        _allow_list = False
        try:
            _allow_list = load_library_allow_list_view(self.load_user_settings() or {})
        except Exception:
            _allow_list = False

        # Size · Big/Medium/Small · • N Clips — List only if Settings restores it.
        self.view_mode_chrome = CardSizeChrome(
            mega_top_pill,
            initial_size=DEFAULT_LIBRARY_CARD_SIZE,
            initial_mode="grid",
            allow_list=_allow_list,
            dense=_DENSITY_COMFORT,
            initial_count="• 0 Clips",
        )
        self.card_size_chrome = self.view_mode_chrome
        self._lbl_view = self.view_mode_chrome.lbl_view
        self.toggle_pill = self.view_mode_chrome.toggle_pill
        self.btn_view_grid = self.view_mode_chrome.btn_view_grid
        self.btn_view_list = self.view_mode_chrome.btn_view_list
        self.lbl_clip_count = self.view_mode_chrome.lbl_count
        self.toggle_style_active = self.view_mode_chrome.toggle_style_active
        self.toggle_style_inactive = self.view_mode_chrome.toggle_style_inactive
        self.view_mode_chrome.add_to_layout(top_pill_layout)

        # BREATHABLE FILTER PAD + SEARCH + TAGS CHIPS
        self.btn_search_pill = SearchPillButton()
        self.btn_search_pill.clicked.connect(self.show_search_menu)
        self.btn_tags_pill = TagsPillButton()
        self.btn_tags_pill.clicked.connect(self.show_tags_menu)
        self.btn_filter_pill = FilterPillButton()

        # Creating the menu and setting up the click handler!
        self.filter_menu = FilterMenu(self.ui)
        self.btn_filter_pill.clicked.connect(self.show_filter_menu)

        top_pill_layout.addWidget(self.btn_search_pill)
        top_pill_layout.addWidget(self.btn_tags_pill)
        top_pill_layout.addWidget(self.btn_filter_pill)

        from PySide6.QtGui import QKeySequence, QShortcut

        self._library_search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self.ui)
        self._library_search_shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
        self._library_search_shortcut.activated.connect(self._on_library_search_shortcut)

        top_bar_layout.addWidget(mega_top_pill)

        # 2. KILLING A QT TABLE 
        from steempeg.ui.library.library_styles import (
            library_grid_stylesheet,
            library_table_stylesheet,
        )

        self.ui.table_clips.setShowGrid(False)

        # (Sorting buttons at the top
        self.ui.table_clips.horizontalHeader().setVisible(True)
        self.ui.table_clips.horizontalHeader().setHighlightSections(False)
        self.ui.table_clips.horizontalHeader().setDefaultAlignment(qtc.Qt.AlignCenter)

        self.ui.table_clips.verticalHeader().setVisible(False)
        self.ui.table_clips.setFrameShape(qtw.QFrame.NoFrame)
        self.ui.table_clips.setHorizontalScrollBarPolicy(qtc.Qt.ScrollBarAlwaysOff)
        self.ui.table_clips.setVerticalScrollBarPolicy(qtc.Qt.ScrollBarAlwaysOff)

        self.ui.table_clips.verticalHeader().setDefaultSectionSize(46) 
        self.ui.table_clips.setIconSize(qtc.QSize(26, 26)) 

        self.ui.table_clips.setStyleSheet(library_table_stylesheet())

        header = self.ui.table_clips.horizontalHeader()
        header.setStretchLastSection(False) 
        self.ui.table_clips.setColumnCount(4)
        self.ui.table_clips.setHorizontalHeaderLabels(["Game Name", "Type", "Date", "Duration"])

        # 1. Killing off wonky interactivity
        header.setSectionResizeMode(0, QHeaderView.Stretch) # Stretches behind the splitter
        header.setSectionResizeMode(1, QHeaderView.Fixed)   # Type – stone
        header.setSectionResizeMode(2, QHeaderView.Fixed)   # Date - stone
        header.setSectionResizeMode(3, QHeaderView.Fixed)   # Duration - stone

        header.setStretchLastSection(False)

        # 2. Assign the ideal width to fixed columns once.
        self.ui.table_clips.setColumnWidth(1, 100) # Type
        self.ui.table_clips.setColumnWidth(2, 160) # Date
        self.ui.table_clips.setColumnWidth(3, 100) # Duration

        # 3. NETFLIX-GRID
        self.grid_clips = qtw.QListWidget()
        self.grid_clips.setViewMode(qtw.QListWidget.IconMode)
        self.grid_clips.setResizeMode(qtw.QListWidget.Adjust)
        self.grid_clips.setSpacing(15)
        # Menu is shown from ClipCard.on_right_click (cards) and the viewport
        # right-press eventFilter (empty area). A customContextMenuRequested
        # connection on top of those would pop a duplicate menu.
        self.grid_clips.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid_clips.viewport().installEventFilter(self)
        self.grid_clips.installEventFilter(self)
        # We strictly fix the card sizes so they don't fly apart when hidden!
        self.grid_clips.setUniformItemSizes(True)
        self.grid_clips.setSelectionMode(qtw.QAbstractItemView.ExtendedSelection)
        self.grid_clips.setDragDropMode(qtw.QAbstractItemView.NoDragDrop)
        self.grid_clips.setMovement(qtw.QListView.Static)
        self.grid_clips.itemSelectionChanged.connect(self.on_grid_selection_changed)
        self.grid_clips.setStyleSheet(library_grid_stylesheet())
        self.grid_clips.setVerticalScrollBarPolicy(qtc.Qt.ScrollBarAlwaysOff)
        # A too-narrow pane used to grow a horizontal bar and slide the
        # cards off the left edge. Columns wrap; they do not scroll sideways.
        self.grid_clips.setHorizontalScrollBarPolicy(qtc.Qt.ScrollBarAlwaysOff)

        original_parent_layout = self.ui.table_clips.parentWidget().layout()
        original_idx = -1
        if original_parent_layout:
            original_idx = original_parent_layout.indexOf(self.ui.table_clips)

        # 4. LIBRARY BLOCK
        self.library_views_container = qtw.QFrame()
        from steempeg.ui import ui_theme as ut
        self.library_views_container.setStyleSheet(ut.elevated_panel_stylesheet())
        views_layout = qtw.QVBoxLayout(self.library_views_container)
        views_layout.setContentsMargins(10, 10, 10, 10)

        self.wrap_library_views_in_stack(views_layout)

        from steempeg.ui.library.library_styles import install_library_scroll_sync

        install_library_scroll_sync(self)

        # 5. Putting It All Together
        self.left_master_layout = qtw.QVBoxLayout()
        self.left_master_layout.setContentsMargins(0, 0, 0, 0)
        self.left_master_layout.setSpacing(LIBRARY_TAB_TO_TOOLBAR_SPACING)

        self.left_master_layout.addLayout(cm_row)
        self.left_master_layout.addLayout(top_bar_layout)
        self.left_master_layout.addWidget(self.library_views_container)

        # Insert our new mega-block back into the SAVED old layout.
        if original_parent_layout:
            # Pin clips ↔ About footer gap (same token as player↔dash air).
            original_parent_layout.setSpacing(LIBRARY_FOOTER_GAP)
            if original_idx != -1: 
                original_parent_layout.insertLayout(original_idx, self.left_master_layout)
            else: 
                original_parent_layout.addLayout(self.left_master_layout)

        # 6. Size / view mode — chrome owns Size popup + optional List
        self.view_mode_chrome.size_changed.connect(self.set_card_size)
        self.view_mode_chrome.mode_changed.connect(self.set_view_mode)
        self._clips_card_size = DEFAULT_LIBRARY_CARD_SIZE
        self._rendered_card_size = DEFAULT_LIBRARY_CARD_SIZE
        self.set_view_mode("grid")
        self.set_card_size(DEFAULT_LIBRARY_CARD_SIZE, persist=False)

    # --- UI INJECTION: SORTING PANEL (NEXT TO FILTER BUTTON) ---
    from PySide6.QtWidgets import QLabel, QComboBox, QSizePolicy

    # 1. Create a text label (like the one in View)
    lbl_sorting = QLabel("Sorting")
    self._lbl_sorting = lbl_sorting
    lbl_sorting.setStyleSheet("color: #888888; font-weight: bold; font-family: " + tok.FONT_APP + "; font-size: 13px;")

    # 2. Creating a stylish sorting dropdown list
    self.combo_sort = QComboBox()
    self.combo_sort.setCursor(Qt.PointingHandCursor)
    # Size to the widest entry, but allow shrink on Deck-class left panes
    # (compact min ~360). Popup still uses the full longest-entry width.
    self.combo_sort.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
    self.combo_sort.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    self.combo_sort.setStyleSheet(compact_combo_stylesheet(settings_popup=True))
    apply_dark_combo_popup(self.combo_sort)

    # 3. Adding elements with attractive icons
    self.combo_sort.addItem(QIcon(get_resource_path("defaultsort.png")), "Default")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort1.png")), "Game Name (A - Z)")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort2.png")), "Game Name (Z - A)")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort1.png")), "Type (A - Z)")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort2.png")), "Type (Z - A)")
    self.combo_sort.addItem(QIcon(get_resource_path("nohealth.png")), "Bad health first")
    self.combo_sort.addItem(QIcon(get_resource_path("health.png")), "Good health first")
    self.combo_sort.addItem(QIcon(get_resource_path("datesort1.png")), "Date (Oldest First)")
    self.combo_sort.addItem(QIcon(get_resource_path("datesort2.png")), "Date (Newest First)")
    self.combo_sort.addItem(QIcon(get_resource_path("durationsort1.png")), "Duration (Shortest)")
    self.combo_sort.addItem(QIcon(get_resource_path("durationsort2.png")), "Duration (Longest)")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort1.png")), "Folder (A - Z)")
    self.combo_sort.addItem(QIcon(get_resource_path("lettersort2.png")), "Folder (Z - A)")
    self.combo_sort.setMaxVisibleItems(14)

    # Same face as Refresh: bold UI stack 13px. QSS alone does not reliably
    # style a non-editable combo's painted text, so set it on the widget.
    from PySide6.QtGui import QFont as _QF
    from steempeg.ui.design_tokens import pin_ui_font

    _sort_font = pin_ui_font(
        self.combo_sort.font(), pixel_size=13, weight=_QF.Weight.Bold
    )
    self.combo_sort.setFont(_sort_font)

    # Field may shrink on Deck panes; popup still sizes to the longest label.
    install_wide_contents_combo_popup(self.combo_sort)

    self.combo_sort.currentIndexChanged.connect(self.apply_sorting)

    # 4. Locate the filter button and elegantly assemble the panel to its LEFT.
    filter_btn = getattr(self, 'btn_filter_pill', None) or getattr(self.ui, 'btn_filter', None)
    if filter_btn and filter_btn.parentWidget() and filter_btn.parentWidget().layout():
        layout = filter_btn.parentWidget().layout()
        idx = layout.indexOf(filter_btn)

        # 4.1. Removing the old button from the main layout (to move it to the new group)
        layout.takeAt(idx)

        # 4.2. Creating a separate container for our Sort/Filter group
        from PySide6.QtWidgets import QHBoxLayout, QWidget, QFrame
        group_widget = QWidget()
        group_widget.setStyleSheet("background: transparent;")
        # Hidden as a unit when chrome has no open library tabs (empty state).
        self._library_sort_filter_group = group_widget
        group_layout = QHBoxLayout(group_widget)
        group_layout.setContentsMargins(0, 0, 0, 0)
        group_layout.setSpacing(0)
        self._sort_filter_group_layout = group_layout

        # 4.3. Placing elements into our new super-container
        group_layout.addWidget(lbl_sorting)
        group_layout.addSpacing(14)
        self._sort_label_spacing_idx = group_layout.count() - 1
        group_layout.addWidget(self.combo_sort)
        search_btn = getattr(self, "btn_search_pill", None)
        if search_btn is not None:
            if layout.indexOf(search_btn) >= 0:
                layout.takeAt(layout.indexOf(search_btn))
            group_layout.addSpacing(4)
            group_layout.addWidget(search_btn)
        tags_btn = getattr(self, "btn_tags_pill", None)
        if tags_btn is not None:
            if layout.indexOf(tags_btn) >= 0:
                layout.takeAt(layout.indexOf(tags_btn))
            group_layout.addSpacing(4)
            group_layout.addWidget(tags_btn)
            group_layout.addSpacing(4)
        else:
            group_layout.addSpacing(2)
        group_layout.addWidget(filter_btn)

        # 4.4. Push the sorting/filter group to the right with a single stretch.
        layout.insertStretch(idx)
        layout.insertWidget(idx + 1, group_widget)


    # "Hide" Arch-Shaped Insert Button
    if hasattr(self.ui, 'settings_tabs'):
        from PySide6.QtWidgets import QPushButton, QWidget, QHBoxLayout, QVBoxLayout, QFrame, QScrollArea, QSizePolicy
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.render_panel import RenderSettingsFrame

        _neo_settings = ut.neo_settings_panel_background()

        # 1. Hide the old tab bar
        self.ui.settings_tabs.tabBar().hide()

        # STEP 1
        # Opaque shell fill on each page (not transparent — Windows can paint that black).
        for i in range(self.ui.settings_tabs.count()):
            widget = self.ui.settings_tabs.widget(i)
            if widget:
                obj_name = widget.objectName()
                if obj_name:
                    widget.setStyleSheet(
                        f"QWidget#{obj_name} {{ background-color: {_neo_settings}; border: none; }}"
                    )
                else:
                    widget.setStyleSheet(
                        f"background-color: {_neo_settings}; border: none;"
                    )

        # --- REMEMBERING THE OLD LOCATION ---
        parent_widget = self.ui.settings_tabs.parentWidget()
        parent_layout = parent_widget.layout() if parent_widget else None
        insert_idx = -1
        if parent_layout:
            insert_idx = parent_layout.indexOf(self.ui.settings_tabs)
            if insert_idx != -1:
                parent_layout.removeWidget(self.ui.settings_tabs)

        _seal_offscreen(self.ui.settings_tabs)

        # 2. MAIN CONTAINER
        # Parent immediately. A parentless card is its own «Steempeg» window
        # for the whole neo build, which runs under the launch splash.
        neo_parent = parent_widget if parent_widget is not None else self.ui
        self.neo_wrapper = RenderSettingsFrame(neo_parent)
        self.neo_wrapper.setObjectName("neo_wrapper")

        neo_layout = QHBoxLayout(self.neo_wrapper)
        neo_layout.setContentsMargins(0, 0, 0, 0)
        neo_layout.setSpacing(0)

        # 3. Neo-nav rail.
        sidebar_frame = QFrame()
        self._neo_sidebar = sidebar_frame
        sidebar_frame.setObjectName("neo_sidebar")
        sidebar_frame.setFixedWidth(220)
        sidebar_frame.setSizePolicy(QSizePolicy.Fixed, QSizePolicy.Expanding)
        sidebar_frame.setStyleSheet("QFrame#neo_sidebar { background: transparent; border: none; }")
        sidebar_layout = QVBoxLayout(sidebar_frame)
        self._neo_sidebar_layout = sidebar_layout
        sidebar_layout.setAlignment(Qt.AlignTop)
        sidebar_layout.setContentsMargins(10, 15, 10, 15)
        sidebar_layout.setSpacing(10)

        pill_style = """
            QPushButton {
                background-color: transparent; color: #a0a0a0;
                border: 2px solid transparent; border-radius: 14px;
                padding: 10px 12px 10px 14px; text-align: left; font-size: 14px; font-weight: 700;
            }
            QPushButton:hover { background-color: #383838; border: 2px solid #5a4b7a; color: #e0e0e0; }
            QPushButton:checked { background-color: #252525; border: 2px solid #8e7cc3; color: #ffffff; }
        """
        self._neo_nav_pill_style_template = True

        self.neo_nav_buttons = []
        from steempeg.ui.icon_assets import neo_nav_tab_icon
        from steempeg.ui.ui_density import NEO_NAV_COMFORT

        # Presets tab must exist before neo buttons are counted.
        from steempeg.ui.render_panel import ensure_presets_tab

        _presets_page = ensure_presets_tab(self.ui)
        _presets_page.setStyleSheet(
            f"QWidget#tab_presets {{ background-color: {_neo_settings}; border: none; }}"
        )

        _neo_icon_sz = 16
        _neo_icon_gap = 8
        for i in range(self.ui.settings_tabs.count()):
            text = NEO_NAV_COMFORT[i] if i < len(NEO_NAV_COMFORT) else self.ui.settings_tabs.tabText(i)
            btn = QPushButton(text)
            btn.setCheckable(True)
            btn.setAutoExclusive(True)
            btn.setCursor(Qt.PointingHandCursor)
            btn.setStyleSheet(pill_style)
            btn.setIcon(neo_nav_tab_icon(i, _neo_icon_sz, trailing_gap=_neo_icon_gap))
            btn.setIconSize(QSize(_neo_icon_sz + _neo_icon_gap, _neo_icon_sz))
            btn.clicked.connect(lambda checked, idx=i: self.ui.settings_tabs.setCurrentIndex(idx))
            sidebar_layout.addWidget(btn)
            self.neo_nav_buttons.append(btn)

        if self.neo_nav_buttons:
            # After Presets tab exists — honour Settings → Default Render panel tab.
            from steempeg.ui.settings_prefs import apply_default_render_tab

            apply_default_render_tab(self)

        self.ui.settings_tabs.currentChanged.connect(
            lambda idx: self.neo_nav_buttons[idx].setChecked(True) if idx < len(self.neo_nav_buttons) else None
        )
        # Make the scroll area size to the active page so short tabs don't get a phantom scrollbar
        self.ui.settings_tabs.currentChanged.connect(self.fit_settings_tab_to_page)

        neo_layout.addWidget(sidebar_frame)

        # 4. Settings content host — opaque shell gray (not #000 void / not transparent).
        self.right_scroll = QScrollArea()
        self.right_scroll.setObjectName("neo_settings_scroll")
        self.right_scroll.setWidgetResizable(True)
        self.right_scroll.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.right_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.right_scroll.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.right_scroll.setStyleSheet(ut.neo_settings_scroll_stylesheet())
        from steempeg.ui.widgets.vertical_scrollbar import (
            ensure_steempg_vertical_scrollbar,
            settings_scrollbar_chrome,
        )

        ensure_steempg_vertical_scrollbar(
            self.right_scroll, chrome=settings_scrollbar_chrome()
        )
        # Palette lock — Windows light theme must not paint the viewport black/white.
        from PySide6.QtGui import QColor, QPalette

        _vp = self.right_scroll.viewport()
        if _vp is not None:
            _vp.setAutoFillBackground(True)
            _pal = _vp.palette()
            _qc = QColor(_neo_settings)
            for _group in (
                QPalette.ColorGroup.Active,
                QPalette.ColorGroup.Inactive,
                QPalette.ColorGroup.Disabled,
            ):
                _pal.setColor(_group, QPalette.ColorRole.Window, _qc)
                _pal.setColor(_group, QPalette.ColorRole.Base, _qc)
            _vp.setPalette(_pal)

        self.ui.settings_tabs.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self.ui.settings_tabs.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.ui.settings_tabs.setStyleSheet(f"""
            QTabWidget {{ background-color: {_neo_settings}; border: none; }}
            QTabWidget::pane {{ border: none; background-color: {_neo_settings}; }}
            QTabWidget > QStackedWidget {{ background-color: {_neo_settings}; border: none; }}
            QStackedWidget > QWidget {{ background-color: {_neo_settings}; }}

            QLabel {{ color: #cccccc; font-weight: bold; background: transparent; font-family: 'Arial'; }}
        """ + settings_panel_stylesheet("""
            QPushButton {
                background-color: #303030; color: #ffffff;
                border: 2px solid #3a3a3a; border-radius: 12px;
                padding: 7px 15px; font-weight: bold; font-family: 'Arial';
            }
            QPushButton:hover { background-color: #262626; border: 2px solid #6b5a8e; }
            QPushButton:pressed { background-color: #141414; border: 2px solid #b29ae7; }
        """))

        # Place tabs in the scroll area. Unseal first — setWidget shows it.
        _unseal_offscreen(self.ui.settings_tabs)
        self.right_scroll.setWidget(self.ui.settings_tabs)

        neo_layout.addWidget(self.right_scroll)

        # 5. Placing our wrapper back in the original location without conflicts
        if parent_layout:
            if insert_idx != -1:
                parent_layout.insertWidget(insert_idx, self.neo_wrapper)
            else:
                parent_layout.addWidget(self.neo_wrapper)

    from steempeg.ui.render_panel import (
        restyle_video_page,
        restyle_audio_page,
        restyle_source_page,
        restyle_export_page,
        restyle_presets_page,
    )
    restyle_video_page(self.ui)
    restyle_audio_page(self.ui)
    restyle_source_page(self.ui)
    restyle_export_page(self.ui)
    restyle_presets_page(self.ui, self)
    self._render_settings_input_filter = RenderSettingsInputFilter(self)
    self.ui.combo_quality.installEventFilter(self._render_settings_input_filter)
    self.ui.combo_fps.installEventFilter(self._render_settings_input_filter)

    # Give each render combo its OWN stylesheet so the field text matches the
    # Source Info value labels (Segoe UI, 14px, bold) instead of the app default.
    if hasattr(self.ui, 'settings_tabs'):
        from PySide6.QtWidgets import QComboBox as _QComboBox
        _combo_qss = settings_panel_stylesheet(
            "QComboBox { font-family: " + tok.FONT_APP + ";"
            " font-size: 13px; font-weight: bold; }"
        )
        for _combo in self.ui.settings_tabs.findChildren(_QComboBox):
            _combo.setStyleSheet(_combo_qss)
            apply_dark_combo_popup(_combo)
    # Collapse non-active settings pages so the scroll area fits the visible page
    if hasattr(self, 'fit_settings_tab_to_page'):
        self.fit_settings_tab_to_page()
    if hasattr(self, 'populate_output_format_combos'):
        self.populate_output_format_combos()
    # Update the bitrate list when changing resolution
    if hasattr(self.ui, 'combo_quality'):
        self.ui.combo_quality.currentTextChanged.connect(self._refresh_pro_encoding_controls)
        self.ui.combo_quality.currentTextChanged.connect(self.on_quality_preset_combo_changed) 
    self._wire_pro_encoding_controls()

    # 4. BINDING BUTTONS TO FUNCTIONS
    _launch_splash_progress(50, "Building chrome…")
    # --- UI INJECTION: COPY BUTTONS ---
    from PySide6.QtWidgets import QHBoxLayout, QPushButton, QWidget, QSizePolicy

    copy_icon_path = get_resource_path("copyfile.png")

    # 1. Source paths now render as per-directory rows with their own copy buttons
    #    (SourcePathsBox in render_panel) — no single wrapper button needed here.

    # 2. Copy button on the output path row (Export tab)
    if hasattr(self.ui, 'output_path_row'):
        path_row = self.ui.output_path_row
        path_layout = path_row.layout()
        if path_layout is not None and not hasattr(self, 'btn_copy_loc'):
            self.btn_copy_loc = QPushButton()
            self.btn_copy_loc.setFixedSize(22, 22)
            self.btn_copy_loc.setToolTip("Copy output path")
            self.btn_copy_loc.setStyleSheet(
                "QPushButton { background: transparent; border: none; border-radius: 6px; }"
                " QPushButton:hover { background: rgba(255, 255, 255, 28); }"
            )
            self.btn_copy_loc.setCursor(Qt.PointingHandCursor)

            if os.path.exists(copy_icon_path):
                self.btn_copy_loc.setIcon(QIcon(copy_icon_path))
            else:
                self.btn_copy_loc.setText("📋")

            self.btn_copy_loc.clicked.connect(
                lambda: QApplication.clipboard().setText(
                    getattr(self, 'current_output_file', "")
                )
            )
            path_layout.addWidget(self.btn_copy_loc, 0, Qt.AlignVCenter)

    # --- UI INJECTION: REFRESH BUTTON ---
    from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QPushButton, QFrame, QSizePolicy

    # --- CIRCLE AND BUTTON STYLES ---
    pill_style = f"""
        QFrame {{ 
            background-color: #2d2d2d; 
            border-radius: 16px; 
            border: 1px solid #383838;
            font-family: {tok.FONT_APP};
        }}
    """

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
            outline: none;
        }
        QPushButton:hover { background-color: #404040; border: 2px solid #6b5a8e; }
        QPushButton:pressed { background-color: #3a324a; border: 2px solid #b29ae7; }
        QPushButton:disabled { background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }
        QPushButton:focus, QPushButton:default {
            background-color: #383838; color: #ffffff; border: 2px solid #444444; outline: none;
        }
        QPushButton::menu-indicator { image: none; }
    """.replace("<<FONT>>", tok.FONT_APP)

    # 1. CREATE ONE COMMON MEGA-CAPSULATE
    mega_pill = QFrame()
    self._footer_mega_pill = mega_pill
    mega_pill.setStyleSheet(pill_style)
    mega_layout = QVBoxLayout(mega_pill)
    mega_layout.setContentsMargins(6, 6, 6, 6) # Slightly increased the margins from the edges of the circle
    mega_layout.setSpacing(4) # Distance between floors
    self._footer_mega_layout = mega_layout
    self._footer_unified_style = unified_table_style

    #2. CREATE TWO FLOORS INSIDE THE CAPSULE
    top_row = QHBoxLayout()
    top_row.setSpacing(4) # Distance between buttons
    bottom_row = QHBoxLayout()
    bottom_row.setSpacing(4)

    mega_layout.addLayout(top_row)
    mega_layout.addLayout(bottom_row)

    #3. PUT THE MEGA-CAPSULE ON THE VERY TOP (INSTEAD OF THE OLD FOLDER BUTTON)
    from steempeg.ui.widgets.folder_picker_button import FolderPickerButton
    from steempeg.ui.widgets.refresh_button import RefreshButton

    old_browse_btn = self.ui.btn_browse
    if old_browse_btn.parentWidget() and old_browse_btn.parentWidget().layout():
        old_browse_btn.parentWidget().layout().replaceWidget(old_browse_btn, mega_pill)
    # replaceWidget orphans the original button but leaves it parented/visible in the
    # left panel — hide it so it doesn't float as a phantom "Choose Folder" up top.
    old_browse_btn.hide()
    old_browse_btn.setParent(None)
    old_browse_btn.deleteLater()

    self.folder_picker = FolderPickerButton()

    self.btn_refresh = RefreshButton()

    #4. TEAR ABOUT AND UPDATE FROM THEIR OLD PLACES
    btn_about = getattr(self.ui, 'btn_about', None)
    btn_update = getattr(self.ui, 'btn_update_check', None)

    if btn_about and btn_about.parentWidget() and btn_about.parentWidget().layout():
        btn_about.parentWidget().layout().removeWidget(btn_about)
    if btn_update and btn_update.parentWidget() and btn_update.parentWidget().layout():
        btn_update.parentWidget().layout().removeWidget(btn_update)

    from steempeg.ui.ui_density import settings_button_label
    from steempeg.ui.ui_density import density_for_width

    btn_settings = QPushButton(settings_button_label(density_for_width(self.ui.width(), widget=self.ui)))
    btn_settings.setObjectName("btn_settings")
    self.ui.btn_settings = btn_settings

    # 5. Color the buttons and add cursors
    if btn_about:
        self._apply_library_footer_button(btn_about, unified_table_style)
    if btn_update:
        self._apply_library_footer_button(btn_update, unified_table_style)
    self._apply_library_footer_button(btn_settings, unified_table_style)

    # 6. LAY OUT THE BUTTONS BY FLOORS (About · Updates · Settings)
    top_row.addWidget(self.folder_picker, 7)
    top_row.addWidget(self.btn_refresh, 3)

    if btn_about: bottom_row.addWidget(btn_about, 1)
    if btn_update: bottom_row.addWidget(btn_update, 1)
    bottom_row.addWidget(btn_settings, 1)

    # Dev Mode button (hidden unless dev_mode is true in settings.json)
    from steempeg.ui.icon_assets import footer_dev_icon

    btn_dev = QPushButton("Dev")
    btn_dev.setObjectName("btn_dev")
    btn_dev.setToolTip("Developer Tools")
    _dev_icon_px = 16
    btn_dev.setIcon(footer_dev_icon(_dev_icon_px))
    btn_dev.setIconSize(QSize(_dev_icon_px, _dev_icon_px))
    self._apply_library_footer_button(btn_dev, unified_table_style)
    btn_dev.setVisible(False)
    self.ui.btn_dev = btn_dev
    bottom_row.addWidget(btn_dev, 1)
    self._refresh_dev_button_visibility()

    # 7. RECOVERING SIGNALS (Presses)
    self.btn_refresh.main_btn.clicked.connect(self.refresh_library)
    if hasattr(self, "setup_refresh_menu"):
        self.setup_refresh_menu()
    # Folder button is rewired by `_sync_library_footer_for_mode` per tab.
    self.folder_picker.main_btn.clicked.connect(self.choose_folder)
    self.folder_picker.add_btn.clicked.connect(self.show_folders_panel)
    if hasattr(self, "_sync_library_footer_for_mode"):
        self._sync_library_footer_for_mode()
    if hasattr(self.ui, 'destination_button'):
        self.ui.destination_button.clicked.connect(self.choose_destination)
    if btn_about: btn_about.clicked.connect(self.show_about_dialog)
    if btn_update: btn_update.clicked.connect(self.check_for_updates)
    btn_settings.clicked.connect(self.show_settings_dialog)
    btn_dev.clicked.connect(self.show_dev_dialog)
    if hasattr(self, "_wire_title_bar_about_updates"):
        self._wire_title_bar_about_updates()
    if hasattr(self, "apply_desktop_shell_tools_placement"):
        self.apply_desktop_shell_tools_placement()
    self.ui.btn_start.clicked.connect(self.start_render_thread)
    self.ui.btn_start.setEnabled(False)

    # Steam Deck / Dev pad → Portable actions (View=Choose clip, Menu=Render, …).
    try:
        from steempeg.input import install_deck_actions

        install_deck_actions(self)
    except Exception:
        logging.exception("Could not install gamepad controls")



    try:
        import PySide6.QtWidgets as qtw
        import PySide6.QtCore as qtc

        # 1. OUR ORIGINAL, BEAUTIFUL STYLES

        # Logs / Start / Pause / Cancel — density reapplies font + padding later.
        self._dash_btn_style_logs = (
            "QPushButton {{ font-family: <<FONT>>; "
            "font-size: {font}px; font-weight: bold; background-color: #383838; color: #ffffff; "
            "border: 2px solid #444444; border-radius: {radius}px; padding: {pad}; }}"
            "QPushButton:hover {{ background-color: #404040; border: 2px solid #6b5a8e; }}"
            "QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #b29ae7; }}"
            "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
            "QPushButton::menu-indicator {{ image: none; width: 0px; height: 0px; }}"
        )
        self._dash_btn_style_start = (
            "QPushButton {{ font-family: <<FONT>>; "
            "font-size: {font}px; font-weight: bold; background-color: #2e6b32; color: #ffffff; "
            "border: 2px solid #3e8e41; border-radius: {radius}px; padding: {pad}; }}"
            "QPushButton:hover {{ background-color: #3e8e41; border: 2px solid #57c75b; }}"
            "QPushButton:pressed {{ background-color: #235226; border: 2px solid #3e8e41; }}"
            "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
        )
        self._dash_btn_style_pause = (
            "QPushButton {{ font-family: <<FONT>>; "
            "font-size: {font}px; font-weight: bold; background-color: #8c7314; color: #ffffff; "
            "border: 2px solid #a88b11; border-radius: {radius}px; padding: {pad}; }}"
            "QPushButton:hover {{ background-color: #a88b11; border: 2px solid #c9a716; }}"
            "QPushButton:pressed {{ background-color: #6b570d; border: 2px solid #a88b11; }}"
            "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
            "QPushButton::menu-indicator {{ image: none; }}"
        )
        self._dash_btn_style_cancel = (
            "QPushButton {{ font-family: <<FONT>>; "
            "font-size: {font}px; font-weight: bold; background-color: #8a2525; color: #ffffff; "
            "border: 2px solid #a82e2e; border-radius: {radius}px; padding: {pad}; }}"
            "QPushButton:hover {{ background-color: #a82e2e; border: 2px solid #cc3939; }}"
            "QPushButton:pressed {{ background-color: #661a1a; border: 2px solid #a82e2e; }}"
            "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
            "QPushButton::menu-indicator {{ image: none; }}"
        )
        self._dash_btn_style_render_settings = (
            "QPushButton {{ font-family: <<FONT>>; "
            "font-size: {font}px; font-weight: bold; background-color: #5a4b7a; color: #ffffff; "
            "border: 2px solid #8e7cc3; border-radius: {radius}px; padding: {pad}; }}"
            "QPushButton:hover {{ background-color: #6b5a8e; border: 2px solid #b29ae7; }}"
            "QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #8e7cc3; }}"
            "QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}"
        )

        # FORCE INJECT STYLES DIRECTLY INTO BUTTONS
        if hasattr(self.ui, 'btn_start'): 
            self.ui.btn_start.setStyleSheet(self._fmt_dash_btn(self._dash_btn_style_start))
            self.ui.btn_start.setMinimumSize(0, 0)
        elif hasattr(self.ui, 'btn_render'): 
            self.ui.btn_render.setStyleSheet(self._fmt_dash_btn(self._dash_btn_style_start))

        if hasattr(self.ui, 'btn_pause'): 
            self.ui.btn_pause.setStyleSheet(self._fmt_dash_btn(self._dash_btn_style_pause))
            self.ui.btn_pause.setMinimumSize(0, 0)

        if hasattr(self.ui, 'btn_cancel'): 
            self.ui.btn_cancel.setStyleSheet(self._fmt_dash_btn(self._dash_btn_style_cancel))
            self.ui.btn_cancel.setMinimumSize(0, 0)

        if hasattr(self, "_apply_desktop_dash_render_icons"):
            self._apply_desktop_dash_render_icons()
        if hasattr(self, "_update_start_button_label"):
            self._update_start_button_label()

        if hasattr(self.ui, 'btn_logs'): 
            self.ui.btn_logs.setStyleSheet(self._fmt_dash_btn(self._dash_btn_style_logs))
            self.ui.btn_logs.setMinimumSize(0, 0)

        # 2. Remove Padding from the Parent Element for Perfect Width Symmetry
        parent_widget = self.ui.btn_start.parentWidget() if hasattr(self.ui, 'btn_start') else None
        if parent_widget:
            parent_widget.setStyleSheet("background: transparent; border: none;")
            if parent_widget.layout():
                # Resetting the outer margins so that the monolith aligns perfectly with the width of the top tabs.
                parent_widget.layout().setContentsMargins(0, 0, 0, 0)

        # 3. Creating Our Single Monolithic Circle
        dash_parent = parent_widget if parent_widget is not None else self.ui
        self.render_dashboard = qtw.QFrame(dash_parent)
        self.render_dashboard.setObjectName("renderDashboard")
        from steempeg.ui import ui_theme as ut
        self.render_dashboard.setStyleSheet(
            ut.elevated_panel_stylesheet(object_name="renderDashboard")
            + " QFrame#renderDashboard QLabel { border: none; background: transparent; }"
        )

        dash_layout = qtw.QVBoxLayout(self.render_dashboard)
        dash_layout.setContentsMargins(18, 16, 18, 16)
        dash_layout.setSpacing(12)

        _status_font = "font-family: " + tok.FONT_APP + ";"

        header_block = qtw.QVBoxLayout()
        header_block.setSpacing(12)
        self._dash_header_block = header_block

        top_row = qtw.QHBoxLayout()
        top_row.setSpacing(4)

        if hasattr(self.ui, 'label_short_summary'):
            self.ui.label_short_summary.hide()

            summary_left = qtw.QWidget()
            summary_left_layout = qtw.QHBoxLayout(summary_left)
            summary_left_layout.setContentsMargins(0, 0, 0, 2)
            summary_left_layout.setSpacing(8)

            self.bottom_icon_label = qtw.QLabel()
            self.bottom_icon_label.setFixedSize(24, 24)

            self.bottom_text_label = ElidedLabel()
            self.bottom_text_label.setStyleSheet(
                f"color: #e0e0e0; font-size: 14px; font-weight: bold; {_status_font}"
            )
            self.bottom_text_label.setMinimumWidth(0)
            self.bottom_text_label.setSizePolicy(
                qtw.QSizePolicy.Policy.Expanding, qtw.QSizePolicy.Policy.Preferred
            )

            summary_left_layout.addWidget(self.bottom_icon_label, 0, qtc.Qt.AlignVCenter)
            summary_left_layout.addWidget(self.bottom_text_label, 1, qtc.Qt.AlignVCenter)
            summary_left.setMinimumWidth(0)
            summary_left.setSizePolicy(
                qtw.QSizePolicy.Policy.Expanding, qtw.QSizePolicy.Policy.Preferred
            )
            top_row.addWidget(summary_left, 1, qtc.Qt.AlignVCenter)

            def reset_bottom_summary():
                # Prefer setPixmap in a square slot — CSS ``image:`` stretches
                # into whatever geometry the label has (ovals on HD layouts).
                from PySide6.QtGui import QPixmap
                from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap
                from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap

                unknown = get_resource_path("unknown_icon.png")
                unknown_pix = shaped_game_icon_pixmap(QPixmap(unknown), 24, ICON_SHAPE_CIRCLE)
                self.bottom_icon_label.setStyleSheet("background: transparent; border: none;")
                apply_square_icon(self.bottom_icon_label, unknown_pix, 24)
                self._bottom_summary_parts = None
                self.bottom_text_label.setText("Select a clip to continue...")

                if hasattr(self, 'custom_icon_label') and hasattr(self, 'custom_text_label'):
                    self.custom_icon_label.setStyleSheet("background: transparent; border: none;")
                    from steempeg.ui.player_header_layout import (
                        player_header_icon_px,
                        set_player_header_game_text,
                    )

                    hdr_px = player_header_icon_px(self)
                    hdr_pix = shaped_game_icon_pixmap(
                        QPixmap(unknown), hdr_px, ICON_SHAPE_CIRCLE
                    )
                    apply_square_icon(self.custom_icon_label, hdr_pix, hdr_px)
                    set_player_header_game_text(
                        self,
                        "Choose a clip to preview...",
                        placeholder=True,
                    )

                if hasattr(self, 'place_logo') and hasattr(self, 'place_text'):
                    self.place_logo.setStyleSheet("background: transparent; border: none;")
                    apply_square_icon(self.place_logo, app_logo_pixmap(80, dpr=1.0), 80)
                    self.place_text.setText("Please select a clip from the library")
                    self.place_text.setStyleSheet("color: #888888; font-size: 14px; font-weight: bold; margin-top: 15px;")

            self.reset_bottom_summary = reset_bottom_summary
            self.reset_bottom_summary()

        _PCT_COL_WIDTH = 40
        _STATUS_ROW_H = 24
        _STATUS_DOT_SIZE = 12

        self.status_dot = qtw.QLabel()
        self.status_dot.setFixedSize(_STATUS_DOT_SIZE, _STATUS_DOT_SIZE)
        self.status_dot.setAlignment(qtc.Qt.AlignCenter)
        self.status_dot.setStyleSheet(
            f"background-color: #4CAF50; border-radius: {_STATUS_DOT_SIZE // 2}px;"
        )

        # Dot sits in the same 40px column as "0%" so they stack vertically.
        dot_col = qtw.QWidget()
        self._dash_dot_column = dot_col
        dot_col.setFixedSize(_PCT_COL_WIDTH, _STATUS_ROW_H)
        dot_col_layout = qtw.QHBoxLayout(dot_col)
        dot_col_layout.setContentsMargins(0, 0, 0, 0)
        dot_col_layout.setSpacing(0)
        dot_col_layout.addStretch()
        dot_col_layout.addWidget(self.status_dot, 0, qtc.Qt.AlignCenter)
        dot_col_layout.addStretch()

        ready_cluster = qtw.QWidget()
        self._dash_ready_cluster = ready_cluster
        ready_cluster.setFixedHeight(_STATUS_ROW_H)
        ready_cluster_layout = qtw.QHBoxLayout(ready_cluster)
        ready_cluster_layout.setContentsMargins(0, 0, 0, 0)
        ready_cluster_layout.setSpacing(4)

        if hasattr(self.ui, 'label_status'):
            status_label = qtw.QLabel("Ready", ready_cluster)
            status_label.setObjectName("label_status")
            status_label.setStyleSheet(
                f"background: transparent; border: none; font-size: 14px; font-weight: bold; {_status_font}"
            )
            status_label.setAlignment(qtc.Qt.AlignRight | qtc.Qt.AlignVCenter)
            status_label.setMinimumWidth(120)
            status_label.setMaximumWidth(280)
            # deleteLater alone leaves the stock green «Ready» painted above
            # the monolith until the event loop runs — dual Ready on cold start.
            old_status = self.ui.label_status
            try:
                old_status.hide()
                old_status.setParent(None)
            except RuntimeError:
                pass
            old_status.deleteLater()
            self.ui.label_status = status_label
            ready_cluster_layout.addWidget(status_label, 0, qtc.Qt.AlignVCenter)

        ready_cluster_layout.addWidget(dot_col, 0, qtc.Qt.AlignVCenter)
        top_row.addWidget(ready_cluster, 0, qtc.Qt.AlignVCenter)

        header_block.addLayout(top_row)

        progress_row = qtw.QHBoxLayout()
        progress_row.setSpacing(8)

        if hasattr(self.ui, 'progress_render'):
            bar = self._install_animated_render_bar(self.render_dashboard)
            progress_row.addWidget(bar, 1)

        if not hasattr(self, 'label_pct'):
            self.label_pct = qtw.QLabel("0%")
        self.label_pct.setFixedWidth(_PCT_COL_WIDTH)
        self.label_pct.setAlignment(qtc.Qt.AlignHCenter | qtc.Qt.AlignVCenter)
        self.label_pct.setStyleSheet(
            f"color: #ffffff; font-weight: bold; font-size: 13px; {_status_font}"
        )
        progress_row.addWidget(self.label_pct, 0)

        header_block.addLayout(progress_row)
        dash_layout.addLayout(header_block)

        # BOTTOM ROW: PERFECTLY ALIGNED, FULL-WIDTH BUTTONS
        btn_row = qtw.QHBoxLayout()
        btn_row.setContentsMargins(0, 0, 0, 0)
        btn_row.setSpacing(12)
        self._dash_btn_row = btn_row

        # Strict Sequence — Start, optional Render Settings (Like a Portable), Pause…
        buttons_queue = ['btn_start', 'btn_pause', 'btn_cancel', 'btn_logs']

        for btn_name in buttons_queue:
            if hasattr(self.ui, btn_name):
                btn = getattr(self.ui, btn_name)
                btn.setSizePolicy(qtw.QSizePolicy.Expanding, qtw.QSizePolicy.Fixed)
                btn.setMinimumHeight(36) 


                # 1. Take the old button style
                old_style = btn.styleSheet()

                # 2. Hardcode the 13px font, just like on the Refresh button!
                btn.setStyleSheet(old_style + "\nQPushButton { font-family: " + tok.FONT_APP + "; font-size: 13px; font-weight: bold; }")

                btn_row.addWidget(btn)
                if btn_name == "btn_start" and not getattr(self, "_portable_shell", False):
                    self._ensure_dash_render_settings_button()
                    settings_btn = getattr(self, "btn_render_settings", None)
                    if settings_btn is not None:
                        btn_row.addWidget(settings_btn)

        dash_layout.addLayout(btn_row)

        # 4. Container Assembly
        if parent_widget and parent_widget.layout():
            pl = parent_widget.layout()
            pl.setContentsMargins(0, 0, 0, 0)
            pl.setSpacing(0)
            pl.addWidget(self.render_dashboard)
            # Stock frame_status chrome (summary / empty progress row) must not
            # sit above the monolith — that was the floating green Ready.
            self._strip_stock_frame_status_chrome(parent_widget)

        if hasattr(self, 'update_status_indicator'):
            self.update_status_indicator("Ready", "ready")
        if hasattr(self, "apply_desktop_render_layout"):
            self.apply_desktop_render_layout()
        try:
            from steempeg.ui.widgets.press_feedback import (
                install_render_chrome_press_feedback,
            )

            install_render_chrome_press_feedback(self)
        except Exception:
            pass

    except Exception as e:
        print(f"Error building ultimate monolithic dashboard: {e}")

    _launch_splash_progress(54, "Preparing dashboard…")
