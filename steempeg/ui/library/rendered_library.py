"""Rendered media library — preview exported .mp4/.mp3/etc. from output folders."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
import re
import time
from datetime import datetime
from PySide6.QtCore import Qt, QPoint, QSize, QTimer, QItemSelection, QItemSelectionModel
from PySide6.QtGui import QFont, QIcon, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
    QFrame,
)
from steempeg.infra import cache
from steempeg.core import games as _games_mod
from steempeg.core.games import game_icon_cache_path
from steempeg.core.rendered_media import (
    extract_poster_frame,
    load_rendered_companion_meta,
    parse_app_id_from_clip_folder,
    parse_app_id_from_name,
    rendered_library_title,
)
from steempeg.infra.locale_time import to_display_datetime
from steempeg.library.rendered_scan import ScannedRenderedFile, _format_file_size
from steempeg.library.rendered_library_cache import (
    files_from_rendered_library_cache,
    save_rendered_library_cache,
)
from steempeg.library.screenshots_library_cache import (
    save_screenshots_library_cache,
    screenshot_thumb_path_nostat,
)
from steempeg.ui.library.rendered_poster_backfill import RenderedPosterBackfillWorker
from steempeg.ui.library.rendered_scan_worker import RenderedScanWorker
from steempeg.ui.library.filters import clip_folder_sort_key
from steempeg.ui.library.grid_view import ClipCard
from steempeg.ui.library.screenshot_photo import ScreenshotPhoto
from steempeg.ui.library.library_tab import LibraryTabStrip, LibraryTabWidget
from steempeg.ui.library.library_styles import (
    install_library_vertical_scrollbar,
    library_grid_stylesheet,
    library_table_stylesheet,
)
from steempeg.ui.message_dialog import (
    steempeg_confirm_delete,
    steempeg_information,
    steempeg_question,
    steempeg_warning,
)


from steempeg.ui.library.rendered_constants import (
    RENDERED_ALL_EXTS,
    RENDERED_AUDIO_EXTS,
    RENDERED_VIDEO_EXTS,
    _ADD_PANEL_BTN,
    _DURATION_SORT_INDICES,
    _FOLDER_SORT_INDICES,
    _FULL_SORT_DEFS,
    _GENERIC_SCREENSHOT_GAMES,
    _HEALTH_SORT_INDICES,
    _LIBRARY_PANEL_DEFS,
    _LIBRARY_TAB_ACTIVE,
    _LIBRARY_TAB_INACTIVE,
    _RENDERED_GAME_FILTER_ROLE,
    _RENDERED_ICON_ROLE,
    _RENDERED_IDLE_FILL_CHUNK,
    _RENDERED_IDLE_FILL_GAP_MS,
    _RENDERED_IDLE_FILL_START_MS,
    _RENDERED_SCROLL_IDLE_MS,
    _RENDERED_THUMB_ROLE,
    _RENDERED_TYPE_FILTER_ROLE,
    _RENDERED_VIEWPORT_CHUNK,
    _RENDERED_VIEWPORT_GAP_MS,
    _RENDERED_VIEWPORT_OVERSCAN_PX,
    _SCREENSHOT_EXTS,
    _SCREENSHOT_HIDDEN_SORT,
    _SCREENSHOTS_SORT_DEFS,
    _SHOT_APP_ID_ROLE,
    _SHOT_GAME_ROLE,
    _SHOT_KEEP_OVERSCAN_BOTTOM_PX,
    _SHOT_KEEP_OVERSCAN_TOP_PX,
    _SHOT_MAX_LIVE_WIDGETS,
    _SHOT_MTIME_ROLE,
    _SHOT_SCROLL_IDLE_MS,
    _SHOT_SOURCE_ROLE,
    _SHOT_THUMB_ROLE,
    _SHOT_VIEWPORT_OVERSCAN_BOTTOM_PX,
    _SHOT_VIEWPORT_OVERSCAN_TOP_PX,
    _TYPE_SORT_INDICES,
    _normalize_screenshot_game_key,
    _parse_screenshot_game_name,
    _rendered_type_label,
    _screenshots_local_sort_index,
    match_screenshot_game_in_cache,
)


from steempeg.ui.library.library_tabs_router import LibraryTabsRouterMixin
from steempeg.ui.library.rendered_videos_controller import RenderedVideosMixin
from steempeg.ui.library.screenshots_scan import ScreenshotsScanMixin
from steempeg.ui.library.screenshots_view import ScreenshotsViewMixin


class RenderedLibraryMixin(LibraryTabsRouterMixin, RenderedVideosMixin, ScreenshotsScanMixin, ScreenshotsViewMixin):
    """Library panel for flat rendered media files (not Steam DASH folders)."""
