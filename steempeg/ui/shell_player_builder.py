"""Build the player container, header bar, timeline, transport controls, and dashboard layout."""
from __future__ import annotations

import os
from steempeg.ui import design_tokens as tok
from steempeg.ui.player.controls.audio import VolumeControlWidget
from steempeg.ui.player.controls.speed import SpeedControlWidget
from steempeg.ui.player.controls.timeline import CustomTimelineWidget
from steempeg.ui.hide_watcher import HideWatcher
import logging
from PySide6.QtCore import Qt, QSize
from PySide6.QtGui import QIcon
from steempeg.ui.shell_helpers import (
    _PLAYBACK_BUTTONS_QSS,
    _PLAYER_SLIDER_QSS,
    _launch_splash_progress,
    _seal_offscreen,
    _unseal_offscreen,
    get_resource_path,
)


def build_player_and_render_shell(self) -> None:
    """Configure video surface, header bar, timeline controls, and render dashboard."""
    _launch_splash_progress(58, "Preparing player…")
    # 1. Give the right panel some breathing room
    from steempeg.ui.layout_defaults import (
        RIGHT_PANEL_BOTTOM_INSET,
        RIGHT_PANEL_SIDE_INSET,
    )

    right_layout = self.ui.right_panel.layout()
    if right_layout:
        # Side/bottom inset; top inset lives on the player wrap so the queue tab
        # can align with Clips Manager without losing player breathing room.
        right_layout.setContentsMargins(
            RIGHT_PANEL_SIDE_INSET, 0, 0, RIGHT_PANEL_BOTTOM_INSET,
        )
        right_layout.setSpacing(8)

    # 2: Taming MPV Player and creating a Border Wrapper
    from PySide6.QtWidgets import QFrame, QStackedLayout, QVBoxLayout, QLabel, QSizePolicy
    from steempeg.ui import ui_theme as ut

    # --- 1. FAKE BLACK BACKGROUND (Fills the entire space) ---
    self.video_wrapper = QFrame()
    self.video_wrapper.setObjectName("playerVideoWrapper")
    self.video_wrapper.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    self.video_wrapper.setStyleSheet(ut.player_video_wrapper_stylesheet())
    self.video_wrapper.installEventFilter(self)

    parent_layout = self.ui.video_container.parentWidget().layout()
    parent_layout.replaceWidget(self.ui.video_container, self.video_wrapper)

    # A layout that keeps the actual video strictly centered
    wrapper_layout = QVBoxLayout(self.video_wrapper)
    wrapper_layout.setContentsMargins(0, 0, 0, 0)

    # --- 2. LIVE VIDEO CONTAINER (Strictly 16:9) ---
    self.aspect_frame = QFrame()
    # Default 3px transparent border to prevent video flickering during cropping.
    self.aspect_frame.setStyleSheet("background-color: #000000; border: none; border-radius: 0px;")
    wrapper_layout.addWidget(self.aspect_frame)

    # 3. STACK WITH PLAYER AND PLUG
    self.video_stack = QStackedLayout(self.aspect_frame)
    self.video_stack.setContentsMargins(3, 3, 3, 3) # Offset to avoid hitting the frame

    # The Real Player
    self.ui.video_container.setStyleSheet("background-color: transparent; border: none;")
    self.video_stack.addWidget(self.ui.video_container)

    # Placeholder canvas (near-black) + centered info chip for logo/text.
    self.placeholder_frame = QFrame()
    self.placeholder_frame.setStyleSheet(ut.player_placeholder_canvas_stylesheet())
    self.placeholder_frame.setObjectName("playerPlaceholderCanvas")
    place_layout = QVBoxLayout(self.placeholder_frame)
    place_layout.setContentsMargins(24, 24, 24, 24)
    place_layout.setAlignment(Qt.AlignCenter)

    self.place_card = QFrame()
    self.place_card.setObjectName("playerPlaceholderCard")
    self.place_card.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
    self.place_card.setStyleSheet(ut.player_placeholder_card_stylesheet())
    card_lay = QVBoxLayout(self.place_card)
    card_lay.setContentsMargins(28, 22, 28, 22)
    card_lay.setSpacing(12)
    card_lay.setAlignment(Qt.AlignCenter)

    self.place_logo = QLabel()
    from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap

    apply_square_icon(self.place_logo, app_logo_pixmap(80, dpr=1.0), 80)

    self.place_text = QLabel("Please select a clip from the library")
    self.place_text.setStyleSheet(
        "color: #888888; font-size: 14px; font-weight: bold;"
    )
    self.place_text.setAlignment(Qt.AlignCenter)

    card_lay.addWidget(self.place_logo, 0, Qt.AlignCenter)
    card_lay.addWidget(self.place_text, 0, Qt.AlignCenter)
    place_layout.addWidget(self.place_card, 0, Qt.AlignCenter)
    self.video_stack.addWidget(self.placeholder_frame)

    # A plain black page shown only during the brief load gap (between selecting a
    # clip and mpv's first decoded frame). It hides the native mpv surface so a
    # stale/last frame can't flash, WITHOUT exposing the "Ready to play" poster.
    self.video_blank_frame = QFrame()
    self.video_blank_frame.setStyleSheet("QFrame { background-color: #000000; border: none; }")
    self.video_stack.addWidget(self.video_blank_frame)

    # When starting, show MAP 2 (Stub)
    self.video_stack.setCurrentWidget(self.placeholder_frame)

    _launch_splash_progress(64, "Building player chrome…")
    # --- CREATE A TOP PANEL  ---
    # Title cluster: icon + game name + info chip. SteempegUI = left;
    # Steam-like = centered via spacers. Status/actions stay right.
    # Portable injects "| Choose a Clip" after the title cluster only.
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QPushButton, QWidget
    from steempeg.ui.design_tokens import with_tooltip_style

    self.player_header_frame = QFrame()
    self.player_header_frame.setObjectName("playerHeaderFrame")
    self.player_header_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
    self.player_header_frame.setStyleSheet(ut.player_header_stylesheet())
    from steempeg.ui.ui_density import COMFORT as _HDR_COMFORT

    from steempeg.ui.layout_defaults import (
        PLAYER_HEADER_CANVAS_GAP,
        PLAYER_HEADER_FRAME_BORDER_V,
    )

    # Fixed height = filled header (chips + pads) + painted canvas gap + QSS
    # border room; empty placeholder must match.
    _hdr_min_h = max(
        int(_HDR_COMFORT.header_chip) + 2 * int(_HDR_COMFORT.header_pad_v),
        int(_HDR_COMFORT.header_min_h),
        int(_HDR_COMFORT.header_icon) + 2 * int(_HDR_COMFORT.header_pad_v),
    ) + PLAYER_HEADER_CANVAS_GAP + int(PLAYER_HEADER_FRAME_BORDER_V)
    self.player_header_frame.setFixedHeight(_hdr_min_h)
    self.player_header_frame.setSizePolicy(
        QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
    )
    header_layout = QHBoxLayout(self.player_header_frame)
    header_layout.setContentsMargins(
        int(_HDR_COMFORT.header_pad_h),
        int(_HDR_COMFORT.header_pad_v),
        int(_HDR_COMFORT.header_pad_h),
        int(_HDR_COMFORT.header_pad_v) + PLAYER_HEADER_CANVAS_GAP,
    )
    header_layout.setSpacing(max(6, int(_HDR_COMFORT.header_pad_h)))

    self.player_header_title = QWidget()
    self.player_header_title.setObjectName("playerHeaderTitle")
    self.player_header_title.setMinimumHeight(
        max(int(_HDR_COMFORT.header_icon), int(_HDR_COMFORT.header_chip))
    )
    title_row = QHBoxLayout(self.player_header_title)
    title_row.setContentsMargins(0, 0, 0, 0)
    title_row.setSpacing(8)

    self.custom_icon_label = QLabel()
    from PySide6.QtGui import QPixmap
    from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap
    from steempeg.ui.icon_utils import apply_square_icon

    _hdr_icon = int(_HDR_COMFORT.header_icon)
    apply_square_icon(
        self.custom_icon_label,
        shaped_game_icon_pixmap(
            QPixmap(get_resource_path("unknown_icon.png")), _hdr_icon, ICON_SHAPE_CIRCLE
        ),
        _hdr_icon,
    )

    self.custom_text_label = QLabel("Select a clip to preview...")
    self.custom_text_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
    self.custom_text_label.setTextFormat(Qt.TextFormat.RichText)
    from steempeg.ui import design_tokens as _hdr_tok
    from steempeg.ui.player_header_layout import player_header_title_qfont

    _hdr_font_px = int(_HDR_COMFORT.header_font)
    self.custom_text_label.setFont(player_header_title_qfont(_hdr_font_px))
    self.custom_text_label.setStyleSheet(
        f"color: white; font-size: {_hdr_font_px}px; font-weight: 700;"
        f"font-family: {_hdr_tok.FONT_APP};"
        "background: transparent; border: none;"
    )

    from steempeg.ui.icon_assets import playinfo_icons
    from steempeg.ui.widgets.chrome_buttons import CenteredToolbarIconButton

    # Match title-bar About/Settings: glyph centered in a circular hover hitbox.
    _INFO_HIT = max(20, int(_HDR_COMFORT.header_chip) - 8)
    _INFO_ICON = max(14, int(_HDR_COMFORT.header_chip_icon))
    _INFO_HIT_R = _INFO_HIT // 2
    self._player_header_info_icon_idle, self._player_header_info_icon_hot = playinfo_icons(
        _INFO_ICON
    )
    self.btn_player_header_info = CenteredToolbarIconButton()
    self.btn_player_header_info.setObjectName("playerHeaderInfo")
    self.btn_player_header_info.setFixedSize(_INFO_HIT, _INFO_HIT)
    self.btn_player_header_info.setIcon(self._player_header_info_icon_idle)
    self.btn_player_header_info.setIconSize(QSize(_INFO_ICON, _INFO_ICON))
    self.btn_player_header_info.setFlat(True)
    self.btn_player_header_info.setCursor(Qt.PointingHandCursor)
    self.btn_player_header_info.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.btn_player_header_info.setAccessibleName("Clip info")
    self.btn_player_header_info.setToolTip("No clip selected")
    self.btn_player_header_info.setEnabled(False)
    # Hidden until a clip is open — empty header shows placeholder text only.
    self.btn_player_header_info.hide()
    self.btn_player_header_info.clicked.connect(self.show_player_header_clip_info_popup)
    self.btn_player_header_info.setStyleSheet(with_tooltip_style(
        "QPushButton#playerHeaderInfo {"
        "background: transparent;"
        "border: none;"
        "padding: 0px;"
        "margin: 0px;"
        "text-align: center;"
        "}"
        "QPushButton#playerHeaderInfo:hover {"
        f"background-color: rgba(255, 255, 255, 0.08);"
        f"border-radius: {_INFO_HIT_R}px;"
        "}"
        "QPushButton#playerHeaderInfo:pressed {"
        f"background-color: rgba(255, 255, 255, 0.12);"
        f"border-radius: {_INFO_HIT_R}px;"
        "}"
        "QPushButton#playerHeaderInfo:disabled {"
        "background-color: transparent;"
        "}"
    ))

    class _HeaderInfoHoverFilter(QObject):
        def eventFilter(self, obj, event):
            owner = self.parent()
            et = event.type()
            if et == QEvent.Type.Enter:
                if owner is not None and hasattr(owner, "refresh_player_header_info"):
                    owner.refresh_player_header_info()
            btn = getattr(owner, "btn_player_header_info", None) if owner else None
            idle = getattr(owner, "_player_header_info_icon_idle", None) if owner else None
            hot = getattr(owner, "_player_header_info_icon_hot", None) if owner else None
            if (
                btn is not None
                and obj is btn
                and idle is not None
                and hot is not None
                and btn.isEnabled()
            ):
                if et in (QEvent.Type.Enter, QEvent.Type.MouseButtonPress):
                    btn.setIcon(hot)
                elif et == QEvent.Type.Leave:
                    btn.setIcon(idle)
                elif et == QEvent.Type.MouseButtonRelease:
                    btn.setIcon(hot if btn.underMouse() else idle)
            return False

    self._header_info_hover_filter = _HeaderInfoHoverFilter(self)
    self.btn_player_header_info.installEventFilter(self._header_info_hover_filter)

    title_row.setAlignment(Qt.AlignmentFlag.AlignVCenter)
    title_row.addWidget(self.custom_icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addWidget(self.custom_text_label, 0, Qt.AlignmentFlag.AlignVCenter)
    title_row.addWidget(self.btn_player_header_info, 0, Qt.AlignmentFlag.AlignVCenter)

    from steempeg.ui.player_header_layout import (
        apply_player_header_layout,
        ensure_header_spacers,
        set_player_header_game_text,
    )

    left_sp, right_sp = ensure_header_spacers(self)
    header_layout.addWidget(left_sp)
    header_layout.addWidget(self.player_header_title)
    header_layout.addWidget(right_sp)
    set_player_header_game_text(
        self,
        "Select a clip to preview...",
        placeholder=True,
    )
    apply_player_header_layout(self)

    # Left dock: loupe + zoom-% (Vegas-style preview zoom — before status chips).
    try:
        from steempeg.ui.player_zoom_chrome import install_player_zoom_chrome

        install_player_zoom_chrome(self)
    except Exception:
        pass

    # Status chips (health + preview badge) | action chips (close, later: preview settings).
    self.player_header_status = QWidget()
    status_row = QHBoxLayout(self.player_header_status)
    status_row.setContentsMargins(0, 0, 0, 0)
    status_row.setSpacing(6)

    self.btn_clip_health = QPushButton()
    self.btn_clip_health.setCursor(Qt.PointingHandCursor)
    self.btn_clip_health.hide()
    self.btn_clip_health.clicked.connect(self.show_clip_health_menu)
    status_row.addWidget(self.btn_clip_health)

    # Chip (not plain QLabel) so In queue can show the same queue.png as portable.
    self.label_playback_badge = QPushButton()
    self.label_playback_badge.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.label_playback_badge.setCursor(Qt.CursorShape.ArrowCursor)
    self.label_playback_badge.setAttribute(
        Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
    )
    self.label_playback_badge.hide()
    status_row.addWidget(self.label_playback_badge)

    self.player_header_actions = QWidget()
    actions_row = QHBoxLayout(self.player_header_actions)
    actions_row.setContentsMargins(0, 0, 0, 0)
    actions_row.setSpacing(6)

    # Lives inside the actions row: as a header-layout item it picked up the
    # wide header spacing on both sides and read as a gap, not a separator.
    self.player_header_divider = QFrame()
    self.player_header_divider.setFrameShape(QFrame.Shape.NoFrame)
    self.player_header_divider.setFixedWidth(1)
    self.player_header_divider.setStyleSheet("background-color: #4a4a4a; border: none;")
    self.player_header_divider.hide()
    actions_row.addWidget(self.player_header_divider, 0, Qt.AlignmentFlag.AlignVCenter)
    from PySide6.QtWidgets import QSpacerItem

    self._player_header_divider_gap = QSpacerItem(4, 0)
    actions_row.addItem(self._player_header_divider_gap)

    from steempeg.ui.icon_assets import close_clip_icon, preview_settings_icon

    _HEADER_ACTION_CHIP = int(_HDR_COMFORT.header_chip)
    _HEADER_ACTION_ICON = int(_HDR_COMFORT.header_chip_icon)
    _HEADER_CHIP = (
        "border-radius: 8px;"
        "padding: 0px;"
        "font-family: " + tok.FONT_APP + ";"
    )

    from steempeg.ui.widgets.chrome_buttons import CenteredIconChipButton

    self.btn_preview_settings = CenteredIconChipButton(
        "#4a9fd8", corner_radius=8.0, border_px=2.0
    )
    self.btn_preview_settings.setFixedSize(_HEADER_ACTION_CHIP, _HEADER_ACTION_CHIP)
    self.btn_preview_settings.setIcon(preview_settings_icon(_HEADER_ACTION_ICON))
    self.btn_preview_settings.setIconSize(QSize(_HEADER_ACTION_ICON, _HEADER_ACTION_ICON))
    self.btn_preview_settings.setCursor(Qt.PointingHandCursor)
    self.btn_preview_settings.setToolTip("Preview quality")
    self.btn_preview_settings.clicked.connect(self.show_preview_quality_menu)
    actions_row.addWidget(self.btn_preview_settings)

    self.btn_close_clip = CenteredIconChipButton(
        "#e05555", corner_radius=8.0, border_px=2.0
    )
    self.btn_close_clip.setFixedSize(_HEADER_ACTION_CHIP, _HEADER_ACTION_CHIP)
    self.btn_close_clip.setIcon(close_clip_icon(_HEADER_ACTION_ICON))
    self.btn_close_clip.setIconSize(QSize(_HEADER_ACTION_ICON, _HEADER_ACTION_ICON))
    self.btn_close_clip.setCursor(Qt.PointingHandCursor)
    self.btn_close_clip.setToolTip("Close clip")
    self.btn_close_clip.clicked.connect(self.close_current_clip)
    actions_row.addWidget(self.btn_close_clip)
    self.player_header_actions.hide()

    header_layout.addWidget(self.player_header_status)
    header_layout.addWidget(self.player_header_actions)
    # Status/actions exist now — re-apply so Steam-like dock mirror + sync
    # filters attach to the right dock (first apply ran before these).
    apply_player_header_layout(self)

    right_layout = self.ui.right_panel.layout()
    if right_layout:
        right_layout.insertWidget(0, self.player_header_frame)

    # Hide old labels from Qt Designer
    if hasattr(self.ui, 'label_player_header'):
        self.ui.label_player_header.hide()
    if hasattr(self.ui, 'label_player_icon'):
        self.ui.label_player_icon.hide()


    self.ui.right_panel.setStyleSheet(_PLAYER_SLIDER_QSS)

    # --- SETTING UP BUTTON ICONS ---
    #1: Erase old text
    self.ui.btn_play.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.ui.btn_skip_back.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    self.ui.btn_skip_forward.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    self.ui.btn_play.setText("")
    self.ui.btn_skip_back.setText("")
    self.ui.btn_skip_forward.setText("")

    # 2. Assign start images (pay attention to the exact file names!)
    self._refresh_playback_artwork()

    # 3. Make them larger so that all the beauty is clearly visible (you can play with the numbers 32, 32)
    self.ui.btn_play.setIconSize(QSize(32, 32))
    self.ui.btn_skip_back.setIconSize(QSize(32, 32))
    self.ui.btn_skip_forward.setIconSize(QSize(32, 32))

    _launch_splash_progress(70, "Wiring player controls…")
    logging.info("Startup: wiring player controls…")
    # --- NEXT-GEN TIMELINE & CONTROLS UI REBUILD ---
    from PySide6.QtWidgets import QVBoxLayout, QHBoxLayout, QWidget, QFrame

    # 1. Mercilessly destroy the old Windows slider
    if hasattr(self.ui, 'slider_timeline'):
        _seal_offscreen(self.ui.slider_timeline)
        self.ui.slider_timeline.deleteLater()
        delattr(self.ui, 'slider_timeline')

    # 2. Adjust button sizes (Make Play button bigger and bolder)
    self.ui.btn_play.setIconSize(QSize(48, 48))
    self.ui.btn_skip_back.setIconSize(QSize(32, 32))
    self.ui.btn_skip_forward.setIconSize(QSize(32, 32))

    # 3. Locate the original horizontal layout to hijack it
    right_layout = self.ui.right_panel.layout()
    if right_layout:
        controls_index = -1
        for i in range(right_layout.count()):
            item = right_layout.itemAt(i)
            if item.layout() and item.layout().objectName() == "layout_player_controls":
                controls_index = i
                break

        if controls_index != -1:
            logging.info("Startup: rebuilding player footer controls")
            old_controls_layout = right_layout.itemAt(controls_index).layout()

            # Extract our widgets from the old layout
            while old_controls_layout.count():
                item = old_controls_layout.takeAt(0)
                if item.widget():
                    # DontShow only for the detach. Do not hide — label_time
                    # and the play buttons are shown again from this footer,
                    # and an explicit hide would keep them off the player.
                    taken = item.widget()
                    try:
                        taken.setAttribute(
                            Qt.WidgetAttribute.WA_DontShowOnScreen, True
                        )
                        taken.setParent(None)
                        taken.setAttribute(
                            Qt.WidgetAttribute.WA_DontShowOnScreen, False
                        )
                    except RuntimeError:
                        pass 

            # 4. Create a styled QFrame container for the footer (matches the header panel)
            self.player_footer_frame = QFrame(self.ui.right_panel)
            self.player_footer_frame.setObjectName("HudFrame")
            self.player_footer_frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

            # Hard height limit (so the panel doesn't bulge like in the photo)
            from PySide6.QtWidgets import QSizePolicy
            self.player_footer_frame.setSizePolicy(
                QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum
            )

            from steempeg.ui.design_tokens import with_tooltip_style
            self.player_footer_frame.setStyleSheet(with_tooltip_style(
                ut.player_footer_stylesheet() + _PLAYBACK_BUTTONS_QSS
            ))

            v_layout = QVBoxLayout(self.player_footer_frame)
            v_layout.setContentsMargins(15, 12, 15, 12)
            v_layout.setSpacing(5)

            # ROW 1: The Custom Timeline
            if not hasattr(self, 'custom_timeline'):
                logging.info("Startup: creating CustomTimelineWidget")
                self.custom_timeline = CustomTimelineWidget(self.player_footer_frame)
                self.custom_timeline.interface_scale_changed.connect(self._apply_player_interface_scale)
                self.custom_timeline.canvas.marker_store.set_cache_dir(self.cache_dir)
            self.custom_timeline.canvas.marker_chrome_changed.connect(
                self.sync_marker_settings_button_visible,
                Qt.ConnectionType.UniqueConnection,
            )
            v_layout.addWidget(self.custom_timeline)
            v_layout.addSpacing(6)
            self._footer_timeline_gap = v_layout.itemAt(v_layout.count() - 1).spacerItem()
            # ROW 2: Volume/Speed | pinned timer | tools — timer never leaves center
            logging.info("Startup: volume/speed controls")
            from steempeg.ui.player.controls.center_pinned_row import CenterPinnedRow

            # 1. LEFT BLOCK (Volume & Speed)
            left_wrap = QWidget()
            lw = QHBoxLayout(left_wrap)
            lw.setContentsMargins(0, 0, 0, 0)
            lw.setSpacing(10) # Gap between volume and speed buttons

            self.volume_control = VolumeControlWidget(self.player_footer_frame)
            self.volume_control.slider.valueChanged.connect(self.set_vlc_volume)

            self.speed_control = SpeedControlWidget(self.player_footer_frame)
            self.speed_control.slider.valueChanged.connect(self.set_vlc_speed)

            lw.addWidget(
                self.volume_control,
                alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            lw.addWidget(
                self.speed_control,
                alignment=Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
            )
            lw.addStretch() # Pushes both buttons nicely to the left!

            # 2. CENTER (Timer) — overlaid on geometric midpoint by CenterPinnedRow
            self.ui.label_time.setAlignment(Qt.AlignCenter)
            self.ui.label_time.setStyleSheet(
                "color: #cccccc; font-size: 13px; font-weight: bold; background: transparent;"
            )
            self.ui.label_time.setMinimumWidth(170)

            # 3. RIGHT BLOCK (Theater + trim buttons)
            right_wrap = QWidget()
            rw = QHBoxLayout(right_wrap)
            rw.setContentsMargins(0, 0, 0, 0)
            rw.setSpacing(10) # Space between buttons

            from PySide6.QtWidgets import QPushButton

            from steempeg.ui.widgets.chrome_buttons import SmoothTrimButton

            # --- TRIM BUTTON (DUAL PURPOSE) ---
            self.btn_trim = SmoothTrimButton()
            self.btn_trim.setParent(self.player_footer_frame)
            self.btn_trim.setFixedHeight(30)
            self.btn_trim.setCursor(Qt.PointingHandCursor)
            self.btn_trim.set_trim_active(False)

            # Try to load custom scissors icon
            trim_icon_path = get_resource_path("trim_icon.png")
            if os.path.exists(trim_icon_path):
                self.btn_trim.setIcon(QIcon(trim_icon_path))
                self.btn_trim.setText(" Trim")
            else:
                self.btn_trim.setText("✂️ Trim")

            # --- THEATER & FULLSCREEN PILL CONTAINER ---
            from steempeg.ui.ui_density import COMFORT as _COMFORT

            _pill_chip_r = _COMFORT.chrome_chip // 2
            self.pill_container = QFrame()
            self.pill_container.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.pill_container.setStyleSheet(
                ut.player_chrome_pill_stylesheet(radius=_pill_chip_r)
            )

            pill_layout = QHBoxLayout(self.pill_container)
            # Add outer padding inside the pill (5px left/right) and 4px spacing between buttons
            pill_layout.setContentsMargins(5, 0, 5, 0)
            pill_layout.setSpacing(4) 

            # 1. THEATER MODE BUTTON
            self.btn_theater = QPushButton()
            self.btn_theater.setFixedSize(40, 40) 
            self.btn_theater.setCursor(Qt.PointingHandCursor)
            self.btn_theater.setToolTip("Theater Mode")
            from steempeg.ui.design_tokens import with_tooltip_style
            _pill_btn_qss = with_tooltip_style("""
                QPushButton { background: transparent; border-radius: 20px; border: none; }
                QPushButton:hover { background: rgba(255, 255, 255, 40); }
            """)
            self.btn_theater.setStyleSheet(_pill_btn_qss)

            self._apply_theater_button_icon(closed=False)
            if self.btn_theater.icon().isNull():
                self.btn_theater.setText("🎦")

            # 2. FULLSCREEN MODE BUTTON
            self.btn_fullscreen = QPushButton()
            self.btn_fullscreen.setFixedSize(40, 40)
            self.btn_fullscreen.setCursor(Qt.PointingHandCursor)
            self.btn_fullscreen.setStyleSheet(_pill_btn_qss)
            self._apply_fullscreen_button_icon(fullscreen=False)
            if self.btn_fullscreen.icon().isNull():
                self.btn_fullscreen.setText("🔲")

            # Connect button signals
            self.btn_theater.clicked.connect(self.toggle_theater_mode)
            self.btn_trim.clicked.connect(self.toggle_trim_state)
            self.btn_fullscreen.clicked.connect(self.toggle_fullscreen)
            try:
                from steempeg.ui.widgets.press_feedback import (
                    install_press_feedback_chip,
                )

                install_press_feedback_chip(self.btn_trim)
            except Exception:
                pass

            pill_layout.addWidget(self.btn_theater)
            pill_layout.addWidget(self.btn_fullscreen)

            # New Cropping Toolbar
            self.trim_tools_pill = QFrame()
            self.trim_tools_pill.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.trim_tools_pill.setStyleSheet(
                ut.player_chrome_pill_stylesheet(radius=_pill_chip_r)
            )

            trim_tools_layout = QHBoxLayout(self.trim_tools_pill)
            trim_tools_layout.setContentsMargins(5, 0, 5, 0)
            trim_tools_layout.setSpacing(4)

            btn_style = with_tooltip_style("""
                QPushButton { background: transparent; border-radius: 20px; border: none; }
                QPushButton:hover { background: rgba(255, 255, 255, 40); }
                QPushButton:pressed { background: rgba(255, 255, 255, 60); }
            """)

            self.btn_clipcut1 = QPushButton()
            self.btn_clipcut1.setFixedSize(40, 40)
            self.btn_clipcut1.setCursor(Qt.PointingHandCursor)
            self.btn_clipcut1.setToolTip("Set Start (Cut Left)")
            self.btn_clipcut1.setStyleSheet(btn_style)
            icon1 = get_resource_path("clipcut1.png")
            if os.path.exists(icon1):
                self.btn_clipcut1.setIcon(QIcon(icon1))
                self.btn_clipcut1.setIconSize(QSize(22, 22))
            else:
                self.btn_clipcut1.setText("⬅️")

            self.btn_clipcut2 = QPushButton()
            self.btn_clipcut2.setFixedSize(40, 40)
            self.btn_clipcut2.setCursor(Qt.PointingHandCursor)
            self.btn_clipcut2.setToolTip("Set End (Cut Right)")
            self.btn_clipcut2.setStyleSheet(btn_style)
            icon2 = get_resource_path("clipcut2.png")
            if os.path.exists(icon2):
                self.btn_clipcut2.setIcon(QIcon(icon2))
                self.btn_clipcut2.setIconSize(QSize(22, 22))
            else:
                self.btn_clipcut2.setText("➡️")

            self.btn_clipcutback = QPushButton()
            self.btn_clipcutback.setFixedSize(40, 40)
            self.btn_clipcutback.setCursor(Qt.PointingHandCursor)
            self.btn_clipcutback.setToolTip("Jump to Start")
            self.btn_clipcutback.setStyleSheet(btn_style)
            iconback = get_resource_path("clipcutback.png")
            if os.path.exists(iconback):
                self.btn_clipcutback.setIcon(QIcon(iconback))
                self.btn_clipcutback.setIconSize(QSize(22, 22))
            else:
                self.btn_clipcutback.setText("⏪")

            self.btn_trim_advanced = QPushButton()
            self.btn_trim_advanced.setFixedSize(40, 40)
            self.btn_trim_advanced.setCursor(Qt.PointingHandCursor)
            self.btn_trim_advanced.setToolTip("Trim Advanced")
            self.btn_trim_advanced.setStyleSheet(btn_style)
            ta_icon = get_resource_path("trimadvanced.png")
            if os.path.exists(ta_icon):
                self.btn_trim_advanced.setIcon(QIcon(ta_icon))
                self.btn_trim_advanced.setIconSize(QSize(22, 22))
            else:
                self.btn_trim_advanced.setText("⚙")

            trim_tools_layout.addWidget(self.btn_clipcut1)
            trim_tools_layout.addWidget(self.btn_clipcut2)
            trim_tools_layout.addWidget(self.btn_clipcutback)
            trim_tools_layout.addWidget(self.btn_trim_advanced)
            self._trim_advanced_placement = "pill"
            self._screenshot_placement = "inline"

            self.trim_tools_pill.hide() # Hide at startup so it doesn't get in the way.

            # Integrating our brilliant Uno =)) logic!
            self.btn_clipcut1.clicked.connect(self.set_trim_start_to_playhead)
            self.btn_clipcut2.clicked.connect(self.set_trim_end_to_playhead)
            self.btn_clipcutback.clicked.connect(self.jump_to_trim_start)
            self.btn_trim_advanced.clicked.connect(self.show_trim_advanced)

            # Marker pill: add mark + Marker Settings (like theater/fullscreen pill)
            from steempeg.ui.design_tokens import with_tooltip_style
            btn_style_marker = with_tooltip_style("""
                QPushButton { background: transparent; border: none; }
                QPushButton:hover { background: rgba(255, 255, 255, 30); border-radius: 6px; }
                QPushButton:pressed { background: rgba(255, 255, 255, 50); }
            """)
            _pill_inner = with_tooltip_style("""
                QPushButton { background: transparent; border-radius: 20px; border: none; }
                QPushButton:hover { background: rgba(255, 255, 255, 40); }
            """)

            self.marker_pill = QFrame()
            self.marker_pill.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            self.marker_pill.setStyleSheet(
                ut.player_chrome_pill_stylesheet(radius=_pill_chip_r)
            )
            marker_pill_layout = QHBoxLayout(self.marker_pill)
            marker_pill_layout.setContentsMargins(5, 0, 5, 0)
            marker_pill_layout.setSpacing(4)

            self.btn_add_marker = QPushButton()
            self.btn_add_marker.setFixedSize(40, 40)
            self.btn_add_marker.setCursor(Qt.PointingHandCursor)
            self.btn_add_marker.setToolTip("Add User Marker")
            self.btn_add_marker.setStyleSheet(_pill_inner)
            icon_marker_btn = get_resource_path("pointuser.png")
            if os.path.exists(icon_marker_btn):
                self.btn_add_marker.setIcon(QIcon(icon_marker_btn))
                self.btn_add_marker.setIconSize(QSize(22, 22))
            else:
                self.btn_add_marker.setText("📍")
            self.btn_add_marker.clicked.connect(self.add_user_marker)

            self.btn_marker_settings = QPushButton()
            self.btn_marker_settings.setFixedSize(40, 40)
            self.btn_marker_settings.setCursor(Qt.PointingHandCursor)
            self.btn_marker_settings.setToolTip("Marker settings")
            self.btn_marker_settings.setStyleSheet(_pill_inner)
            from steempeg.ui.icon_assets import marker_settings_icon

            m_icon = marker_settings_icon(22)
            if not m_icon.isNull():
                self.btn_marker_settings.setIcon(m_icon)
                self.btn_marker_settings.setIconSize(QSize(22, 22))
            else:
                self.btn_marker_settings.setText("⚙")
            self.btn_marker_settings.clicked.connect(self.show_marker_settings)

            marker_pill_layout.addWidget(self.btn_add_marker)
            marker_pill_layout.addWidget(self.btn_marker_settings)
            # Empty clip: pin only — sync grows the gear in when pins appear.
            self.btn_marker_settings.hide()
            self.sync_marker_settings_button_visible()

            # NEW CAMERA BUTTON
            self.btn_screenshot = QPushButton()
            self.btn_screenshot.setFixedSize(40, 40)
            self.btn_screenshot.setCursor(Qt.PointingHandCursor)
            self.btn_screenshot.setToolTip("Take Screenshot")
            self.btn_screenshot.setStyleSheet(btn_style_marker)

            icon_camera = get_resource_path("camera.png")
            if os.path.exists(icon_camera):
                self.btn_screenshot.setIcon(QIcon(icon_camera))
                self.btn_screenshot.setIconSize(QSize(22, 22))
            else:
                self.btn_screenshot.setText("📸")

            self.btn_screenshot.clicked.connect(lambda: self.take_screenshot())

            # ASSEMBLING THE PANEL 
            rw.addStretch() 
            rw.addWidget(self.marker_pill, alignment=Qt.AlignVCenter) 
            rw.addWidget(self.btn_screenshot, alignment=Qt.AlignVCenter) 
            rw.addWidget(self.trim_tools_pill, alignment=Qt.AlignVCenter)
            rw.addWidget(self.btn_trim, alignment=Qt.AlignVCenter)
            rw.addWidget(self.pill_container, alignment=Qt.AlignVCenter)

            # Remember original layout index for seamless restoring
            self.controls_layout_index = controls_index

            self._footer_controls_row = CenterPinnedRow(
                left_wrap, self.ui.label_time, right_wrap, self.player_footer_frame
            )
            v_layout.addWidget(self._footer_controls_row)
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                ensure_adaptive_trim_hook,
                sync_trim_tools_placement,
            )

            ensure_adaptive_trim_hook(self)
            sync_trim_tools_placement(self, animate=False)

            # ROW 3: The Playback Buttons (Centered horizontally)

            # Reverting the playback buttons back to their normal, clean sizes
            self.ui.btn_play.setIconSize(QSize(48, 48))
            self.ui.btn_skip_back.setIconSize(QSize(32, 32))
            self.ui.btn_skip_forward.setIconSize(QSize(32, 32))

            self.ui.btn_play.setToolTip("Play / Pause")
            self.ui.btn_skip_back.setToolTip("Skip Back 15s")
            self.ui.btn_skip_forward.setToolTip("Skip Forward 15s")

            # --- ENABLE FINGER CURSORS ---
            self.ui.btn_play.setCursor(Qt.PointingHandCursor)
            self.ui.btn_skip_back.setCursor(Qt.PointingHandCursor)
            self.ui.btn_skip_forward.setCursor(Qt.PointingHandCursor)

            h_layout = QHBoxLayout()
            h_layout.setSpacing(8)
            h_layout.addStretch() # Pushes buttons to center

            self.ui.btn_skip_back.setParent(self.player_footer_frame)
            self.ui.btn_play.setParent(self.player_footer_frame)
            self.ui.btn_skip_forward.setParent(self.player_footer_frame)

            h_layout.addWidget(self.ui.btn_skip_back)
            h_layout.addWidget(self.ui.btn_play)
            h_layout.addWidget(self.ui.btn_skip_forward)

            h_layout.addStretch() # Pushes buttons to center

            self._apply_playback_button_styles()

            v_layout.addLayout(h_layout)
            self._footer_scaled_layouts = ((lw, 10), (rw, 10), (h_layout, 8))

            from PySide6.QtWidgets import QSplitter, QWidget, QVBoxLayout
            # 1. Original button insert
            right_layout.insertWidget(controls_index, self.player_footer_frame)


            # THE PERFECT SPLITTER

            # 2. Vacuum absolutely everything out of the right-hand panel
            all_items = []
            while right_layout.count():
                all_items.append(right_layout.takeAt(0))

            self.main_v_splitter = QSplitter(Qt.Vertical, self.ui)

            from steempeg.ui.layout_defaults import (
                DESKTOP_BOTTOM_PANE_SPACING,
                MAIN_V_SPLIT_BOTTOM_PAD,
                MAIN_V_SPLIT_TOP_PAD,
                PLAYER_COLUMN_SPACING,
            )

            # 3. Top Box (Player and Buttons)
            self.top_v_wrap = QWidget(self.main_v_splitter)
            top_v_layout = QVBoxLayout(self.top_v_wrap)
            # Breath before the splitter handle (not a thick dark band).
            top_v_layout.setContentsMargins(0, 0, 0, MAIN_V_SPLIT_TOP_PAD)
            top_v_layout.setSpacing(PLAYER_COLUMN_SPACING)

            # 4. Bottom Box (Tabs and Status)
            self.bottom_v_wrap = QWidget(self.main_v_splitter)
            bottom_v_layout = QVBoxLayout(self.bottom_v_wrap)
            bottom_v_layout.setContentsMargins(0, MAIN_V_SPLIT_BOTTOM_PAD, 0, 0)
            # Neo ↔ dash gap (tighter than right_panel's generic 8).
            bottom_v_layout.setSpacing(DESKTOP_BOTTOM_PANE_SPACING)

            # 5. Carefully arrange the components into two boxes.
            put_in_bottom = False
            for item in all_items:
                # Neo / tabs / dash — dash alone must count too (Like a Portable
                # may have already parked neo before this vacuum runs).
                w = item.widget()
                if w is not None and w in (
                    getattr(self.ui, "settings_tabs", None),
                    getattr(self, "neo_wrapper", None),
                    getattr(self, "render_dashboard", None),
                ):
                    put_in_bottom = True

                target_layout = bottom_v_layout if put_in_bottom else top_v_layout

                # Transferring safely, preserving all proportions and springs
                if item.widget(): target_layout.addWidget(item.widget())
                elif item.layout(): target_layout.addLayout(item.layout())
                elif item.spacerItem(): target_layout.addItem(item.spacerItem())

            from PySide6.QtWidgets import QSizePolicy
            from PySide6.QtCore import QObject, QEvent
            # 1. FIX PLAYER BUTTONS STRETCHING:
            # video_container lives inside video_wrapper — stretch the wrapper or
            # leftover top-pane height pools under the timeline as a dark band.
            vw = getattr(self, "video_wrapper", None)
            if vw is not None:
                vw.setSizePolicy(
                    QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
                )
                top_v_layout.setStretchFactor(vw, 1)
            else:
                top_v_layout.setStretchFactor(self.ui.video_container, 1)

            # 2. FIX STATUS BAR EXPANDING:
            # Prevent the bottom status bar from becoming huge when tabs hide.
            if hasattr(self.ui, 'frame_status'):
                self.ui.frame_status.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)


            if hasattr(self, 'neo_wrapper'):
                bottom_v_layout.setStretchFactor(self.neo_wrapper, 1)
            elif hasattr(self.ui, 'settings_tabs'):
                bottom_v_layout.setStretchFactor(self.ui.settings_tabs, 1)



            self.hide_watcher = HideWatcher(self.main_v_splitter)
            if hasattr(self.ui, 'settings_tabs'):
                self.ui.settings_tabs.installEventFilter(self.hide_watcher)

            # 6. Assembling the Splitter
            self.main_v_splitter.addWidget(self.top_v_wrap)
            self.main_v_splitter.addWidget(self.bottom_v_wrap)

            self.main_v_splitter.setCollapsible(0, False) # The player is immortal
            self.main_v_splitter.setCollapsible(1, True)  # Tabs can be collapsed/hidden
            from steempeg.ui.layout_defaults import (
                STEAM_DECK_HEIGHT,
                STEAM_DECK_WIDTH,
                default_main_v_splitter_sizes,
            )

            _avail_h = self.ui.height() or STEAM_DECK_HEIGHT
            _avail_w = self.ui.width() or STEAM_DECK_WIDTH
            self.main_v_splitter.setSizes(
                default_main_v_splitter_sizes(_avail_w, _avail_h)
            )
            self.main_v_splitter.splitterMoved.connect(
                self._on_main_v_splitter_moved
            )
            # Theme-aware handle first; layout sync may hide it (Like a Portable).
            try:
                from steempeg.ui.layout_defaults import vertical_splitter_handle_qss
                from steempeg.ui.ui_theme import splitter_handle_colors

                idle, hover = splitter_handle_colors(vertical=True)
                self.main_v_splitter.setStyleSheet(
                    vertical_splitter_handle_qss(idle, hover)
                )
            except Exception:
                self.main_v_splitter.setStyleSheet("""
                QSplitter::handle {
                    background-color: #444444;
                    margin: 0px 40px;
                    border-radius: 2px;
                    height: 4px;
                }
                QSplitter::handle:hover {
                    background-color: #b29ae7;
                }
            """)
            # Like a Portable: park neo + glue dash now that the v-splitter exists.
            if hasattr(self, "apply_desktop_render_layout"):
                self.apply_desktop_render_layout()

            # 7. Place the splitter back into the CLEAN right-hand panel.
            self.right_content_wrap = QWidget(self.ui.right_panel)
            self.right_content_wrap.setAttribute(Qt.WA_StyledBackground, True)
            self.right_content_wrap.setStyleSheet("background: transparent;")
            right_content_layout = QVBoxLayout(self.right_content_wrap)
            from steempeg.ui.layout_defaults import (
                QUEUE_SPLITTER_GUTTER,
                RIGHT_PANEL_PLAYER_TOP_INSET,
            )
            # Player top inset + gutter before the queue splitter.
            right_content_layout.setContentsMargins(
                0, RIGHT_PANEL_PLAYER_TOP_INSET, QUEUE_SPLITTER_GUTTER, 0,
            )
            right_content_layout.setSpacing(0)
            right_content_layout.addWidget(self.main_v_splitter)

            from steempeg.ui.layout_defaults import (
                DEFAULT_QUEUE_VIEW,
                DEFAULT_RIGHT_H_SPLITTER_SIZES,
            )
            from steempeg.ui.render_queue_panel import RenderQueuePanel

            queue_view = self.get_layout_setting("queue_view_mode", DEFAULT_QUEUE_VIEW)
            self.render_queue_panel = RenderQueuePanel(
                queue_view, self.ui
            )
            self.render_queue_panel._app = self
            # Closed at startup (sizes […, 0]); keep min at 0 until the pane opens
            # so nested mins cannot fight Clips Manager on the outer splitter.
            self.render_queue_panel.setMinimumWidth(0)
            self.render_queue_panel.job_selected.connect(self.on_queue_job_selected)
            self.render_queue_panel.job_go_to_clip_requested.connect(self.go_to_queue_job_clip)
            self.render_queue_panel.job_remove_requested.connect(self.remove_queue_job)
            self.render_queue_panel.job_reorder_requested.connect(self.reorder_queue_job)
            self.render_queue_panel.job_reorder_after_requested.connect(self.reorder_queue_job_after)
            self.render_queue_panel.clear_queue_requested.connect(self.clear_render_queue)
            self.render_queue_panel.history_requested.connect(self.show_render_queue_history)
            self.render_queue_panel.view_mode_changed.connect(
                lambda mode: self.save_layout_setting("queue_view_mode", mode)
            )
            dismissed = bool(
                self.load_user_settings().get("render_queue_empty_hint_dismissed", False)
            )
            self.render_queue_panel.set_empty_hint_dismissed(dismissed)
            self.render_queue_panel.empty_hint_dismissed_changed.connect(
                lambda checked: self.save_user_settings(
                    "render_queue_empty_hint_dismissed", bool(checked)
                )
            )
            from steempeg.ui.smart_deletor_controller import SmartDeletorController

            self._smart_deletor_ctl = SmartDeletorController(self, parent=self.render_queue_panel)
            self.render_queue_panel.smart_deletor_created.connect(self._smart_deletor_ctl.attach)
            self.render_queue_panel.smart_deletor_open_changed.connect(
                lambda is_open: self.save_layout_setting("smart_deletor_open", bool(is_open))
            )
            self.render_queue_panel.page_changed.connect(
                lambda page: self.save_layout_setting("queue_panel_page", page)
            )
            if self.get_layout_setting("smart_deletor_open", False):
                self.render_queue_panel.set_smart_deletor_open(
                    True,
                    activate=self.get_layout_setting("queue_panel_page", "queue") == "smart_deletor",
                )

            self.right_h_splitter = QSplitter(Qt.Horizontal, self.ui)
            self.right_h_splitter.setObjectName("right_h_splitter")
            self.right_h_splitter.setHandleWidth(6)
            self.right_h_splitter.setChildrenCollapsible(True)
            self.right_h_splitter.setStyleSheet(self.ui.main_splitter.styleSheet())
            self.right_h_splitter.splitterMoved.connect(self._on_right_h_splitter_moved)

            right_layout.addWidget(self.right_content_wrap)

            panel_idx = self.ui.main_splitter.indexOf(self.ui.right_panel)
            _seal_offscreen(self.ui.right_panel)
            self.ui.right_panel.setMinimumWidth(0)
            _unseal_offscreen(self.ui.right_panel)
            self.right_h_splitter.addWidget(self.ui.right_panel)
            # addWidget leaves an already-hidden child hidden. The seal hid
            # the panel so the detach could not map a window; show it again
            # now that the splitter is its parent.
            self.ui.right_panel.show()
            self.right_h_splitter.addWidget(self.render_queue_panel)
            # After addWidget — setCollapsible before children is Index out of range.
            # Player column may collapse to 0 so the two handles can "kiss"
            # (Clips | Queue with no middle scrap). False here + a 360px floor
            # made the right handle constantly bounce back.
            self.right_h_splitter.setCollapsible(0, True)
            self.right_h_splitter.setCollapsible(1, True)
            self.ui.main_splitter.insertWidget(panel_idx, self.right_h_splitter)
            # Allow Clips to push the whole right column away (kiss from the left).
            self.ui.main_splitter.setChildrenCollapsible(True)
            self.ui.main_splitter.setCollapsible(0, True)
            self.ui.main_splitter.setCollapsible(1, True)
            self.ui.main_splitter.splitterMoved.connect(self._on_main_splitter_moved)
            self.right_h_splitter.setSizes(DEFAULT_RIGHT_H_SPLITTER_SIZES)
            self.install_splitter_rules()
            self.apply_shell_side_layout(restore_widths=False)
            try:
                from steempeg.ui.splitter_telemetry import install_splitter_telemetry

                install_splitter_telemetry(self)
            except Exception:
                logging.debug("splitter telemetry install skipped", exc_info=True)
            try:
                from steempeg.ui.player.controls.timeline import (
                    sync_sniper_sensor_pref_from_host,
                )

                sync_sniper_sensor_pref_from_host(self)
            except Exception:
                logging.debug("sniper sensor pref sync skipped", exc_info=True)

            if hasattr(self, "_load_persisted_render_queue"):
                self._load_persisted_render_queue()
                self._update_start_button_label()
                # Restore last-session open/closed — do not force open yet.
                # Geometry settle (_ensure_startup_queue_open) applies width.
                self._restore_queue_panel_collapsed_from_settings()
                self.apply_queue_hover()
                self.refresh_render_queue_panel(sync_splitter=True)

            # Shared Desktop/Portable panel snapshot (render_export_settings).
            try:
                from steempeg.ui.portable.sheets import ensure_render_settings_restored

                ensure_render_settings_restored(self)
            except Exception:
                pass

            # Saving the new index for Fullscreen
            self.controls_layout_index = top_v_layout.indexOf(self.player_footer_frame)
            try:
                from steempeg.ui.layout_defaults import apply_player_layout_mode

                apply_player_layout_mode(self)
            except Exception:
                pass
            self._refresh_player_footer_chrome(_COMFORT)
            self.custom_timeline.pause_requested.connect(self.on_timeline_press)
            self.custom_timeline.seek_requested.connect(self.on_timeline_seek)
            self.custom_timeline.playhead_time_changed.connect(self.on_timeline_playhead_moved)
            self.custom_timeline.resume_requested.connect(self.on_timeline_release)
            self.custom_timeline.trim_changed.connect(self.on_trim_changed)
            self.custom_timeline.trim_state_changed.connect(self.on_trim_state_changed)
            self.custom_timeline.screenshot_requested.connect(self.take_screenshot)
            self.custom_timeline.add_marker_requested.connect(self.add_user_marker)
            self.custom_timeline.open_steam_screenshot_requested.connect(
                self.open_steam_screenshot_for_marker
            )
            self.custom_timeline.open_steam_screenshot_folder_requested.connect(
                self.open_steam_screenshot_folder_for_marker
            )
            self.custom_timeline.open_marker_settings_requested.connect(
                self.open_marker_settings_for_marker
            )
            self.custom_timeline.duplicate_marker_requested.connect(
                self.duplicate_user_marker
            )
            logging.info("Startup: player controls wired")

    _launch_splash_progress(74, "Starting video engine…")
