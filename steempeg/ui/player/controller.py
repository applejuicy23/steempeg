"""Video playback and the player surface, mixed into the main application.

These methods drive the mpv-backed player: opening and closing clips, play/pause,
volume and speed, the timeline and trim controls, fullscreen/theatre mode,
screenshots and markers. They run on the application instance and reach its widgets
and player through self.
"""
from __future__ import annotations

from steempeg.infra.logging import get_media_logger, make_mpv_log_handler
from steempeg.ui import design_tokens as tok
import logging
import os
import re
import subprocess
import sys
import threading
import time
from PySide6.QtCore import QEvent, QEventLoop, QObject, Qt, QPropertyAnimation, QTimer
from PySide6.QtGui import QCursor, QIcon, QPainterPath, QPixmap, QRegion
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMenu,
    QPushButton,
    QSizePolicy,
    QToolTip,
    QVBoxLayout,
    QWidget,
)
from steempeg.core.dash import health
from steempeg.core.trim_preview import MultiTrimPreviewController
from steempeg.core.rendered_media import (
    duration_from_source_clip,
    is_sane_media_duration,
    load_rendered_companion_meta,
    probe_media_duration_sec,
)
from steempeg.infra.paths import get_resource_path, get_save_directory
from steempeg.ui.pro_appearance import playback_transport_icon
from steempeg.ui.player.immersive_chrome import enter_immersive_chrome, exit_immersive_chrome
from steempeg.ui.window_chrome import (
    collapse_content_insets,
    enable_frameless,
    poke_frame,
    refresh_dwm_chrome,
    restore_content_insets,
    set_window_transitions,
    soft_full_redraw,
)
from steempeg.ui.player.surface_input import VideoSurfaceInput
from steempeg.ui.player.thumbnails import PreviewSniperWorker, ThumbnailBatchThread
from steempeg.ui.message_dialog import steempeg_information, steempeg_warning
from steempeg.ui.player.playback_surface import PlayerPlaybackSurfaceMixin
from steempeg.ui.player.trim_and_seek import PlayerTrimSeekMixin
from steempeg.ui.player.clip_loading import PlayerClipLoadingMixin
from steempeg.ui.player.markers_screenshots_quality import PlayerMarkersQualityMixin


_FS_TRACE = os.environ.get("STEEMPEG_FS_TRACE") == "1"


def _fstrace(msg, *args):
    if _FS_TRACE:
        logging.info("[fstrace] %.3f " + msg, time.perf_counter(), *args)


class PlayerMixin(
    PlayerPlaybackSurfaceMixin,
    PlayerTrimSeekMixin,
    PlayerClipLoadingMixin,
    PlayerMarkersQualityMixin,
    VideoSurfaceInput,
):
    def _keep_deprecated_library_pill_hidden(self):
        """Old Clips Manager title pill — only hide if still the orphaned legacy widget.

        The live Grid/List + Sorting toolbar is ``library_toolbar_pill``; do not hide it
        when leaving theatre/fullscreen (that used to wipe the sort/filter row).
        """
        pill = getattr(self, "mega_top_pill", None)
        toolbar = getattr(self, "library_toolbar_pill", None)
        # Legacy name accidentally pointed at the toolbar — never hide that.
        if pill is not None and pill is not toolbar:
            if pill.objectName() == "deprecatedLibraryPill":
                pill.hide()

    def _set_left_library_panel_visible(self, visible: bool):
        """Toggle the whole library column — do not show/hide tab children individually."""
        # Warm Clips Manager borrows left_panel into its sheet. Hiding it for
        # theatre/fullscreen would leave Add a Clip opening an empty dialog.
        if (
            not visible
            and hasattr(self.ui, "left_panel")
            and self._portable_clip_picker_owns_library()
        ):
            return
        if hasattr(self.ui, 'left_panel'):
            self.ui.left_panel.setVisible(visible)
        elif hasattr(self.ui, 'table_clips'):
            left_wrapper = self.ui.table_clips.parentWidget()
            if left_wrapper and "Splitter" not in type(left_wrapper).__name__ and left_wrapper.objectName() != "centralwidget":
                left_wrapper.setVisible(visible)
            else:
                self.ui.table_clips.setVisible(visible)
        self._keep_deprecated_library_pill_hidden()

    def _portable_clip_picker_owns_library(self) -> bool:
        """True when left_panel currently lives inside the warm Clips Manager sheet."""
        panel = getattr(getattr(self, "ui", None), "left_panel", None)
        dlg = getattr(self, "_portable_clip_picker_dlg", None)
        if panel is None or dlg is None:
            return False
        try:
            w = panel
            while w is not None:
                if w is dlg:
                    return True
                w = w.parentWidget()
        except RuntimeError:
            return False
        return False

    def apply_portable_theatre_shell(self):
        """Steam Deck / portable shell: theatre-only, no docks. Locked until shell changes."""
        self._portable_shell = True
        # Keep comfort chrome — Deck-narrow width must not lerp settings/combos down.
        if hasattr(self, "_apply_responsive_layout_mins"):
            self._apply_responsive_layout_mins(apply_density=True)
        tb = getattr(self, "title_bar", None) or getattr(
            getattr(self, "ui", None), "title_bar", None
        )
        if tb is not None and hasattr(tb, "set_shell_tools_visible"):
            tb.set_shell_tools_visible(True)
        if hasattr(self, "_refresh_dev_button_visibility"):
            self._refresh_dev_button_visibility()
        if getattr(self, "is_fullscreen", False):
            return
        if not getattr(self, "is_theater", False):
            self.toggle_theater_mode()
        # Re-assert after fullscreen exit: immersive restore can flash desktop handles
        # before this runs (is_theater already True → toggle_theater_mode no-ops).
        if hasattr(self.ui, "main_splitter"):
            self._set_splitter_handle_visible(self.ui.main_splitter, False)
        if hasattr(self, "main_v_splitter"):
            self._set_splitter_handle_visible(self.main_v_splitter, False)
        if hasattr(self, "_hide_right_h_splitter_handle"):
            self._hide_right_h_splitter_handle()
        if hasattr(self, "btn_theater"):
            self.btn_theater.hide()
        from steempeg.ui.portable import ensure_portable_chrome

        ensure_portable_chrome(self)

    def toggle_theater_mode(self):
        """ Safely collapses side and bottom panels, aware of Fullscreen state, and swaps icon. """
        # Portable shell stays in theatre — exit would bring docks/splitters back.
        if getattr(self, "_portable_shell", False) and getattr(self, "is_theater", False):
            return

        if getattr(self, 'is_fullscreen', False):
            self.toggle_fullscreen()

        ui_visible = bool(getattr(self, "ui", None) is not None and self.ui.isVisible())
        if ui_visible:
            self._freeze_mpv_surface(True, hold_frame=True)
            self._set_shell_paint_frozen(True)

        try:
            self.is_theater = not getattr(self, 'is_theater', False)

            # Capture the real (expanded) splitter sizes the moment we enter theatre,
            # while the side/bottom panels are still visible. Hiding them next makes the
            # splitter report 0 for those panes, so we need this snapshot to restore a
            # clean layout if the user jumps theatre -> fullscreen -> exit.
            if self.is_theater:
                self._save_splitter_sizes(getattr(self.ui, 'main_splitter', None), '_pre_theater_main_sizes')
                self._save_splitter_sizes(getattr(self, 'main_v_splitter', None), '_pre_theater_v_sizes')
                self._save_splitter_sizes(getattr(self, 'right_h_splitter', None), '_pre_theater_h_sizes')

            self._set_left_library_panel_visible(not self.is_theater)

            if hasattr(self.ui, 'main_splitter'):
                self._set_splitter_handle_visible(self.ui.main_splitter, not self.is_theater)

            # Exit: honour Screenshots / rendered-preview dock rules (don't force-show
            # neo+dash then hide them a tick later — that double-laid-out the shell).
            if self.is_theater:
                dock_visible = False
                self._render_dock_visible = False
            else:
                dock_visible = True
                if hasattr(self, "_should_show_render_dock"):
                    try:
                        dock_visible = bool(self._should_show_render_dock())
                    except Exception:
                        dock_visible = True
                self._render_dock_visible = dock_visible

            if hasattr(self, 'bottom_v_wrap'):
                self.bottom_v_wrap.setVisible(dock_visible)

            if hasattr(self.ui, 'settings_tabs'):
                self.ui.settings_tabs.setVisible(dock_visible)
            if hasattr(self, 'neo_wrapper'):
                self.neo_wrapper.setVisible(dock_visible)

            if hasattr(self.ui, 'btn_start'):
                bottom_wrapper = self.ui.btn_start.parentWidget()
                if bottom_wrapper and "Splitter" not in type(bottom_wrapper).__name__ and bottom_wrapper.objectName() != "centralwidget":
                    bottom_wrapper.setVisible(dock_visible)
            if hasattr(self, 'render_dashboard'):
                self.render_dashboard.setVisible(dock_visible)
            if hasattr(self, 'render_queue_panel'):
                self.render_queue_panel.setVisible(not self.is_theater)
            if hasattr(self, 'right_h_splitter') and self.is_theater:
                sizes = self.right_h_splitter.sizes()
                total = sum(sizes) if sum(sizes) > 0 else 1
                self.right_h_splitter.setSizes([total, 0])
                if hasattr(self, "_queue_on_left") and self._queue_on_left():
                    main = getattr(getattr(self, "ui", None), "main_splitter", None)
                    if main is not None:
                        main_sizes = main.sizes()
                        main_total = sum(main_sizes) if sum(main_sizes) > 0 else int(main.width() or 1)
                        main.setSizes([0, max(int(main_total), 1)])
                # Remember original handle geometry so we can restore the exact
                # same thickness as the left splitter (it is not always equal to
                # QUEUE_SPLITTER_GUTTER).
                live_w = int(self.right_h_splitter.handleWidth() or 0)
                self._pre_theater_right_handle_width = live_w if live_w > 0 else 6
                handle = self._splitter_handle(self.right_h_splitter, 1)
                self._pre_theater_right_handle_visible = (
                    handle.isVisible() if handle is not None else True
                )
                # Collapse the queue splitter handle itself — otherwise a thick dark
                # strip remains on the right and breaks symmetry with the left edge.
                self._hide_right_h_splitter_handle()

            footer = getattr(self, "_footer_mega_pill", None)
            if footer is not None:
                footer.setVisible(not self.is_theater)

            if hasattr(self, "apply_desktop_shell_tools_placement"):
                self.apply_desktop_shell_tools_placement()
            elif not self.is_theater:
                if hasattr(self.ui, 'btn_about'): self.ui.btn_about.setVisible(True)
                if hasattr(self.ui, 'btn_update_check'): self.ui.btn_update_check.setVisible(True)
                if hasattr(self.ui, 'btn_settings'): self.ui.btn_settings.setVisible(True)
            else:
                if hasattr(self.ui, 'btn_about'): self.ui.btn_about.setVisible(False)
                if hasattr(self.ui, 'btn_update_check'): self.ui.btn_update_check.setVisible(False)
                if hasattr(self.ui, 'btn_settings'): self.ui.btn_settings.setVisible(False)

            if hasattr(self, 'video_wrapper'):
                try:
                    from steempeg.ui import ui_theme as ut

                    if self.is_theater:
                        # Black stage, but keep Reunited side outlines when prefs say so
                        # (otherwise header/footer lines stop at the video — Emily 6 Sep).
                        self.video_wrapper.setStyleSheet(
                            ut.player_video_wrapper_stylesheet(background="black")
                        )
                    else:
                        self.video_wrapper.setStyleSheet(ut.player_video_wrapper_stylesheet())
                except Exception:
                    self.video_wrapper.setStyleSheet(
                        "background-color: black; border: none;"
                        if self.is_theater
                        else "background-color: transparent; border: none;"
                    )
                try:
                    from steempeg.ui.layout_defaults import restore_player_chrome_after_immersive

                    restore_player_chrome_after_immersive(self)
                except Exception:
                    pass

            # Player↔dock gap: 10px only when the bottom dock is actually shown.
            if hasattr(self, 'top_v_wrap') and self.top_v_wrap.layout():
                portable_like = False
                if hasattr(self, "_desktop_render_layout_is_portable_like"):
                    try:
                        portable_like = bool(self._desktop_render_layout_is_portable_like())
                    except Exception:
                        portable_like = False
                if self.is_theater or portable_like:
                    margin_bottom = 0
                else:
                    margin_bottom = 10 if dock_visible else 0
                self.top_v_wrap.layout().setContentsMargins(0, 0, 0, margin_bottom)

            # Player top inset + queue-edge margin (hover uses ClipCard-side inset).
            if hasattr(self, "sync_player_wrap_insets"):
                self.sync_player_wrap_insets(theater=self.is_theater)

            # Restore the queue splitter handle after leaving theatre (we zeroed it on enter).
            if hasattr(self, 'right_h_splitter') and not self.is_theater:
                # Restore the original handle width/visibility instead of hardcoding
                # constants; otherwise theatre toggling can make the right handle
                # thicker than the left.
                restored_width = getattr(self, '_pre_theater_right_handle_width', None)
                try:
                    restored_width = int(restored_width) if restored_width is not None else 6
                except (TypeError, ValueError):
                    restored_width = 6
                if restored_width <= 0:
                    restored_width = 6
                handle = self._splitter_handle(self.right_h_splitter, 1)
                if handle is not None:
                    try:
                        handle.setMinimumWidth(0)
                        handle.setMaximumWidth(16777215)
                        handle.setStyleSheet("")
                    except RuntimeError:
                        pass
                self.right_h_splitter.setHandleWidth(restored_width)
                restored_visible = getattr(self, '_pre_theater_right_handle_visible', None)
                if restored_visible is None:
                    restored_visible = True
                self._set_splitter_handle_visible(self.right_h_splitter, bool(restored_visible))
                if hasattr(self, "apply_hidden_shell_splitter_handles"):
                    self.apply_hidden_shell_splitter_handles()

                # Theatre forced the queue to 0; that is not a user collapse. Mirror
                # fullscreen's _exit_immersive_layout restore latch so sync reopens
                # the pane when it was open before theatre.
                pre_h = getattr(self, "_pre_theater_h_sizes", None)
                pre_main = getattr(self, "_pre_theater_main_sizes", None)
                was_open = False
                if hasattr(self, "_queue_width_from_saved_sizes"):
                    was_open = self._queue_width_from_saved_sizes(pre_main, pre_h) > 48
                else:
                    was_open = (
                        isinstance(pre_h, (list, tuple))
                        and len(pre_h) >= 2
                        and int(pre_h[1]) > 48
                    )
                if was_open:
                    self._queue_user_collapsed = False
                    self._queue_splitter_restore_open = True
                    try:
                        if (
                            hasattr(self, "_queue_on_left")
                            and self._queue_on_left()
                            and isinstance(pre_main, (list, tuple))
                            and len(pre_main) >= 2
                        ):
                            self.ui.main_splitter.setSizes([int(x) for x in pre_main])
                        if isinstance(pre_h, (list, tuple)) and len(pre_h) >= 2:
                            self.right_h_splitter.setSizes([int(x) for x in pre_h])
                    except Exception:
                        pass
                    if hasattr(self, "_persist_queue_panel_open"):
                        try:
                            self._persist_queue_panel_open(True)
                        except Exception:
                            pass

            # Theatre keeps the normal content padding (only true fullscreen goes flush).
            restore_content_insets(self.ui)

            # --- THE MAGIC SWAP ---
            if hasattr(self, 'btn_theater'):
                if hasattr(self, "_apply_theater_button_icon"):
                    self._apply_theater_button_icon(closed=bool(self.is_theater))
                elif self.is_theater:
                    icon_path = get_resource_path("theatremodeclosed.png")
                    if not os.path.exists(icon_path): icon_path = get_resource_path("theatremodeclosed.jpg")

                    if os.path.exists(icon_path):
                        self.btn_theater.setIcon(QIcon(icon_path))
                    else:
                        self.btn_theater.setText("❌")
                else:
                    icon_path = get_resource_path("theatremode.png")
                    if os.path.exists(icon_path):
                        self.btn_theater.setIcon(QIcon(icon_path))
                    else:
                        self.btn_theater.setText("🎦")
                    if hasattr(self, "_sync_chrome_button_icon_size"):
                        self._sync_chrome_button_icon_size(self.btn_theater)

                self.btn_theater.clearFocus()
                QApplication.postEvent(self.btn_theater, QEvent(QEvent.Type.Leave))

            if not self.is_theater and hasattr(self, '_sync_queue_splitter_visibility'):
                self._sync_queue_splitter_visibility()
            if hasattr(self, '_sync_library_mode_chrome'):
                self._sync_library_mode_chrome()
            try:
                from steempeg.ui.player.controls.adaptive_trim_tools import (
                    sync_trim_tools_placement,
                )

                sync_trim_tools_placement(self)
            except Exception:
                pass
        finally:
            if ui_visible:
                self._activate_window_layouts()
                self._sync_mpv_transition_geometry()
                self._set_shell_paint_frozen(False)
                self.ui.repaint()
                self._freeze_mpv_surface(False)

    def _save_splitter_sizes(self, splitter, attr_name):
        if splitter is None:
            return
        setattr(self, attr_name, splitter.sizes())

    @staticmethod
    def _splitter_handle(splitter, index: int = 1):
        """Return splitter handle or None (portable may be single-pane → no handle)."""
        if splitter is None:
            return None
        try:
            if splitter.count() <= index:
                return None
            return splitter.handle(index)
        except Exception:
            return None

    def _set_splitter_handle_visible(self, splitter, visible: bool, index: int = 1) -> None:
        handle = self._splitter_handle(splitter, index)
        if handle is not None:
            handle.setVisible(bool(visible))
            if visible:
                try:
                    from PySide6.QtCore import Qt

                    handle.unsetCursor()
                    if splitter.orientation() == Qt.Orientation.Horizontal:
                        handle.setCursor(Qt.CursorShape.SplitHCursor)
                    else:
                        handle.setCursor(Qt.CursorShape.SplitVCursor)
                except RuntimeError:
                    pass

    def _save_right_h_splitter_handle(self, width_attr: str, visible_attr: str) -> None:
        splitter = getattr(self, "right_h_splitter", None)
        if splitter is None:
            return
        # Never snapshot an already-collapsed immersive width (0) as the restore
        # target — that is how the player|queue seam stays missing after FS exit.
        live_w = int(splitter.handleWidth() or 0)
        if live_w <= 0:
            live_w = int(getattr(self, "_pre_theater_right_handle_width", 0) or 0)
        if live_w <= 0:
            live_w = 6
        setattr(self, width_attr, live_w)
        handle = self._splitter_handle(splitter, 1)
        # Width-0 handles report not visible; still restore as shown for desktop.
        visible = True
        if handle is not None and live_w > 0:
            visible = bool(handle.isVisible())
        setattr(self, visible_attr, visible)

    def _restore_right_h_splitter_handle(self) -> None:
        splitter = getattr(self, "right_h_splitter", None)
        if splitter is None:
            return
        width = getattr(self, "_immersive_right_h_handle_width", None)
        visible = getattr(self, "_immersive_right_h_handle_visible", None)
        if width is None:
            width = getattr(self, "_pre_theater_right_handle_width", None)
        if visible is None:
            visible = getattr(self, "_pre_theater_right_handle_visible", None)
        try:
            width = int(width) if width is not None else 6
        except (TypeError, ValueError):
            width = 6
        if width <= 0:
            width = 6
        if visible is None:
            visible = True
        handle = self._splitter_handle(splitter, 1)
        if handle is not None:
            try:
                handle.setMinimumWidth(0)
                handle.setMaximumWidth(16777215)
                handle.setStyleSheet("")
            except RuntimeError:
                pass
        splitter.setHandleWidth(width)
        self._set_splitter_handle_visible(splitter, bool(visible))

    def _hide_right_h_splitter_handle(self) -> None:
        splitter = getattr(self, "right_h_splitter", None)
        if splitter is None:
            return
        self._set_splitter_handle_visible(splitter, False)
        splitter.setHandleWidth(0)
        # Stylesheet paint can still draw a dark seam when width is 0.
        handle = self._splitter_handle(splitter, 1)
        if handle is not None:
            try:
                handle.setFixedWidth(0)
                handle.setStyleSheet(
                    "background: transparent; border: none; margin: 0px;"
                )
            except RuntimeError:
                pass

    def _clamp_queue_panel_for_immersive(self, collapsed: bool) -> None:
        """Collapse queue without hide() so the right_h handle survives Qt layout."""
        hover = getattr(self, "_queue_hover", None)
        if hover is not None and hasattr(hover, "set_suspended"):
            try:
                hover.set_suspended(bool(collapsed))
            except Exception:
                pass
        if collapsed and hasattr(self, "_hide_right_h_splitter_handle"):
            try:
                self._hide_right_h_splitter_handle()
            except Exception:
                pass
        if hasattr(self, "sync_player_wrap_insets"):
            try:
                self.sync_player_wrap_insets(
                    theater=bool(getattr(self, "is_theater", False))
                )
            except Exception:
                pass
        # Immersive must stay flush — never leave QUEUE_SPLITTER_GUTTER / Hover air.
        if collapsed and (
            bool(getattr(self, "is_fullscreen", False))
            or bool(getattr(self, "is_theater", False))
        ):
            wrap = getattr(self, "right_content_wrap", None)
            lay = wrap.layout() if wrap is not None else None
            if lay is not None:
                try:
                    lay.setContentsMargins(0, 0, 0, 0)
                except RuntimeError:
                    pass
        # Floating hover keeps the panel in the overlay — nothing to clamp in the splitter.
        if hasattr(self, "_queue_hover_is_floating") and self._queue_hover_is_floating():
            return
        panel = getattr(self, "render_queue_panel", None)
        if panel is None:
            return
        if collapsed:
            if getattr(self, "_pre_immersive_queue_max_width", None) is None:
                try:
                    self._pre_immersive_queue_max_width = int(panel.maximumWidth())
                except Exception:
                    self._pre_immersive_queue_max_width = 16777215
            panel.setMinimumWidth(0)
            panel.setMaximumWidth(0)
            return
        saved = getattr(self, "_pre_immersive_queue_max_width", None)
        try:
            panel.setMaximumWidth(16777215 if saved is None else max(int(saved), 0))
        except Exception:
            panel.setMaximumWidth(16777215)
        self._pre_immersive_queue_max_width = None

    def _collapse_splitter(self, splitter, keep_index):
        if splitter is None:
            return
        sizes = splitter.sizes()
        total = sum(sizes) if sum(sizes) > 0 else (
            splitter.width() if splitter.orientation() == Qt.Horizontal else splitter.height()
        )
        total = max(int(total), 1)
        if keep_index == 0:
            splitter.setSizes([total, 0])
        else:
            splitter.setSizes([0, total])

    def _set_hide_watcher_suppressed(self, suppressed: bool):
        watcher = getattr(self, 'hide_watcher', None)
        if watcher is not None:
            watcher.set_suppressed(suppressed)

    def _save_immersive_splitter_sizes(self):
        self._save_splitter_sizes(getattr(self.ui, 'main_splitter', None), '_immersive_main_splitter_sizes')
        self._save_splitter_sizes(getattr(self, 'main_v_splitter', None), '_immersive_v_splitter_sizes')
        self._save_splitter_sizes(getattr(self, 'right_h_splitter', None), '_immersive_h_splitter_sizes')

    def _enter_immersive_layout(self):
        """Collapse splitters only — sizes must be saved before panels are hidden."""
        self._collapse_splitter(getattr(self.ui, 'main_splitter', None), keep_index=1)
        self._collapse_splitter(getattr(self, 'main_v_splitter', None), keep_index=0)
        self._collapse_splitter(getattr(self, 'right_h_splitter', None), keep_index=0)
        # Keep queue mapped: hide() drops the right_h handle until a later open.
        self._clamp_queue_panel_for_immersive(True)

    def _exit_immersive_layout(self, is_theater=False):
        # Stay collapsed when landing back in theatre (portable shell); only
        # desktop exit must reopen the queue maxWidth clamp.
        self._clamp_queue_panel_for_immersive(bool(is_theater))
        if hasattr(self.ui, 'main_splitter') and hasattr(self, '_immersive_main_splitter_sizes'):
            self.ui.main_splitter.setSizes(self._immersive_main_splitter_sizes)
        if hasattr(self, 'main_v_splitter') and hasattr(self, '_immersive_v_splitter_sizes'):
            self.main_v_splitter.setSizes(self._immersive_v_splitter_sizes)
        if hasattr(self, 'right_h_splitter') and hasattr(self, '_immersive_h_splitter_sizes'):
            self.right_h_splitter.setSizes(self._immersive_h_splitter_sizes)
        if not is_theater and hasattr(self, '_sync_queue_splitter_visibility'):
            # Immersive exit restores pre-collapse sizes; allow one reopen pass
            # if that snapshot had the queue open and the user had not collapsed.
            imm_h = getattr(self, '_immersive_h_splitter_sizes', None)
            imm_main = getattr(self, '_immersive_main_splitter_sizes', None)
            queue_was_open = False
            if hasattr(self, "_queue_width_from_saved_sizes"):
                queue_was_open = self._queue_width_from_saved_sizes(imm_main, imm_h) > 48
            else:
                queue_was_open = (
                    imm_h is not None
                    and len(imm_h) >= 2
                    and int(imm_h[1]) > 48
                )
            if queue_was_open and not bool(getattr(self, '_queue_user_collapsed', False)):
                self._queue_splitter_restore_open = True
            self._sync_queue_splitter_visibility()

    def _immersive_screen_geometry(self):
        screen = self.ui.screen() or QApplication.primaryScreen()
        return screen.geometry() if screen else self.ui.geometry()

    def _enter_immersive_chrome(self):
        if hasattr(self.ui, "title_bar"):
            self.ui.title_bar.hide()
        enter_immersive_chrome(self.ui, self._immersive_screen_geometry())
        try:
            from steempeg.ui.window_chrome import refresh_windows_edge_resize

            refresh_windows_edge_resize(self.ui)
        except Exception:
            pass
        # Square DWM corners for edge-to-edge fill (normal shell uses ROUND).
        try:
            refresh_dwm_chrome(self.ui)
        except Exception:
            pass
        self.ui.raise_()
        self.ui.activateWindow()

    def _is_player_idle_placeholder(self) -> bool:
        """True when the stack shows the idle 'Please select a clip…' page."""
        return (
            hasattr(self, 'video_stack')
            and hasattr(self, 'placeholder_frame')
            and self.video_stack.currentWidget() is self.placeholder_frame
        )

    def _show_immersive_transition_cover(self):
        # The cover masks whatever the enter/exit switch still flashes. Disable via
        # Settings → Advanced → Skip grey flash, or STEEMPEG_FS_COVER=0.
        try:
            from steempeg.ui.settings_prefs import immersive_transition_cover_enabled

            cover_on = immersive_transition_cover_enabled()
        except Exception:
            cover_on = os.environ.get("STEEMPEG_FS_COVER") != "0"
        if not cover_on:
            self._immersive_cover_gen = getattr(self, '_immersive_cover_gen', 0) + 1
            return
        if getattr(self, '_immersive_transition_cover', None) is None:
            cover = QWidget()
            cover.setObjectName('immersiveTransitionCover')
            cover.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
            )
            cover.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            cover.setStyleSheet("background-color: #1e1e1e;")
            self._immersive_transition_cover = cover
        cover = self._immersive_transition_cover
        cover.setGeometry(self._immersive_screen_geometry())
        cover.show()
        cover.raise_()
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)
        # Generation so a stale failsafe from enter cannot uncover mid-exit.
        self._immersive_cover_gen = getattr(self, '_immersive_cover_gen', 0) + 1
        gen = self._immersive_cover_gen
        QTimer.singleShot(900, lambda g=gen: self._hide_immersive_transition_cover_if(g))

    def _hide_immersive_transition_cover_if(self, gen: int) -> None:
        if getattr(self, '_immersive_cover_gen', 0) != gen:
            return
        self._hide_immersive_transition_cover()

    def _hide_immersive_transition_cover(self):
        cover = getattr(self, '_immersive_transition_cover', None)
        if cover is not None:
            cover.hide()

    def _reassert_frameless_caption(self) -> None:
        """Force NCCALCSIZE + dark DWM so native Aero caption cannot paint a frame."""
        try:
            # Full style re-assert (not only SetWindowPos) — cold first maximize
            # after fullscreen otherwise paints Aero for a frame.
            enable_frameless(self.ui)
            poke_frame(self.ui)
            refresh_dwm_chrome(self.ui)
            # RedrawWindow erases straight through Qt's disabled updates, and Qt
            # then declines to repaint — the erased edges are the black/transparent
            # frame around the video. The thaw repaints everything anyway.
            if not getattr(self, '_shell_paint_frozen', False):
                soft_full_redraw(self.ui)
        except Exception:
            pass
        if not getattr(self, '_shell_paint_frozen', False):
            QApplication.processEvents(QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents)

    def _finish_fullscreen_enter(self):
        """Finalize fullscreen layout, repaint atomically, and reveal the live video."""
        try:
            if not getattr(self, 'is_fullscreen', False):
                self.ui._suppress_dwm_ghost_timer = False
                set_window_transitions(self.ui, True)
                self._freeze_mpv_surface(False)
                self._set_shell_paint_frozen(False)
                return
            if sys.platform == "win32":
                try:
                    import ctypes
                    from ctypes import wintypes

                    from steempeg.ui.player.immersive_chrome import (
                        win32_monitor_bounds,
                        win32_set_bounds,
                    )

                    bounds = win32_monitor_bounds(self.ui)
                    if bounds is not None:
                        wr = wintypes.RECT()
                        ok = bool(
                            ctypes.windll.user32.GetWindowRect(
                                int(self.ui.winId()), ctypes.byref(wr)
                            )
                        )
                        cur = (wr.left, wr.top, wr.right - wr.left, wr.bottom - wr.top)
                        if not ok or cur != tuple(bounds):
                            win32_set_bounds(self.ui, *bounds)
                    else:
                        self.ui.setGeometry(self._immersive_screen_geometry())
                except Exception:
                    self.ui.setGeometry(self._immersive_screen_geometry())
            else:
                geo = self._immersive_screen_geometry()
                self.ui.setGeometry(geo)
                try:
                    if not (self.ui.windowState() & Qt.WindowState.WindowFullScreen):
                        self.ui.showFullScreen()
                    else:
                        self.ui.setGeometry(geo)
                except Exception:
                    pass

            self._activate_window_layouts()
            self._sync_mpv_transition_geometry()
        finally:
            self._set_shell_paint_frozen(False)
            if self.ui.isVisible():
                self.ui.repaint()
            self._freeze_mpv_surface(False)
            self.ui._suppress_dwm_ghost_timer = False
            set_window_transitions(self.ui, True)
            self._hide_immersive_transition_cover()
            if getattr(self, 'is_fullscreen', False):
                if hasattr(self, 'player_footer_frame'):
                    self.align_fullscreen_hud()
                    self.player_footer_frame.show()
                    self.player_footer_frame.raise_()
                    try:
                        from steempeg.ui.player.controls.adaptive_trim_tools import (
                            schedule_sync_trim_tools_placement,
                        )

                        schedule_sync_trim_tools_placement(self)
                    except Exception:
                        pass
                if self._is_player_idle_placeholder():
                    if hasattr(self, 'fs_timer'):
                        self.fs_timer.stop()
                elif hasattr(self, 'wake_up_fullscreen_controls'):
                    self.wake_up_fullscreen_controls()
                self._show_immersive_esc_hint()
                self.ui.raise_()
                self.ui.activateWindow()
                self.ui.setCursor(Qt.CursorShape.ArrowCursor)
            _fstrace("ENTER complete (atomic)")

    def _activate_window_layouts(self):
        for layout in (
            self.ui.layout() if hasattr(self.ui, 'layout') else None,
            self.ui.right_panel.layout() if hasattr(self.ui, 'right_panel') else None,
            getattr(self, 'top_v_wrap', None) and self.top_v_wrap.layout(),
            getattr(self, 'bottom_v_wrap', None) and self.bottom_v_wrap.layout(),
        ):
            if layout is not None:
                layout.activate()
        self.ui.updateGeometry()

    def _get_immersive_esc_hint(self):
        if getattr(self, '_immersive_esc_hint', None) is None:
            # Dark pill like the FS HUD strip. Do NOT use WA_TranslucentBackground —
            # on Windows that drops QLabel stylesheet fills (text-only ghost).
            # Rounded corners via setMask, same pattern as align_fullscreen_hud.
            from steempeg.ui import ui_theme as ut

            font_px = 15
            hint = QLabel("Press ESC to exit full screen")
            hint.setWindowFlags(
                Qt.WindowType.Tool
                | Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.NoDropShadowWindowHint
            )
            hint.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
            hint.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            hint.setStyleSheet(ut.immersive_esc_hint_stylesheet(font_px=font_px))
            font = hint.font()
            font = tok.pin_ui_font(font)
            font.setBold(True)
            font.setPixelSize(font_px)
            hint.setFont(font)
            self._immersive_esc_hint = hint
        return self._immersive_esc_hint

    def _refresh_immersive_esc_hint_chrome(self) -> None:
        """Restyle the ESC pill after Default ↔ TrueDark (cached QLabel)."""
        hint = getattr(self, "_immersive_esc_hint", None)
        if hint is None:
            return
        try:
            from steempeg.ui import ui_theme as ut

            hint.setStyleSheet(ut.immersive_esc_hint_stylesheet(font_px=15))
        except RuntimeError:
            pass

    def _position_immersive_esc_hint(self):
        hint = getattr(self, '_immersive_esc_hint', None)
        if hint is None:
            return
        screen_geo = self._immersive_screen_geometry()
        hint.adjustSize()
        w, h = hint.width(), hint.height()
        path = QPainterPath()
        path.addRoundedRect(0.0, 0.0, float(w), float(h), 16.0, 16.0)
        hint.setMask(QRegion(path.toFillPolygon().toPolygon()))
        hint.move(
            screen_geo.x() + max(0, (screen_geo.width() - w) // 2),
            screen_geo.y() + 36,
        )

    def _show_immersive_esc_hint(self):
        hint = self._get_immersive_esc_hint()
        self._refresh_immersive_esc_hint_chrome()
        self._position_immersive_esc_hint()

        effect = hint.graphicsEffect()
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(hint)
            hint.setGraphicsEffect(effect)
        effect.setOpacity(1.0)

        anim = getattr(self, '_immersive_hint_fade_anim', None)
        if anim is not None:
            anim.stop()

        hint.show()
        hint.raise_()

        fade = QPropertyAnimation(effect, b"opacity", hint)
        fade.setDuration(600)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.finished.connect(hint.hide)
        self._immersive_hint_fade_anim = fade
        QTimer.singleShot(2200, fade.start)

    def _hide_immersive_esc_hint(self):
        anim = getattr(self, '_immersive_hint_fade_anim', None)
        if anim is not None:
            anim.stop()
        hint = getattr(self, '_immersive_esc_hint', None)
        if hint is not None:
            hint.hide()

    def _restore_windowed_chrome(self):
        """Title bar + maximized/normal state back, before the layout rebuild.

        The title bar has to be visible first so WM_NCCALCSIZE re-applies the
        maximized inset — a restored maximized window otherwise overhangs the
        monitor and covers the taskbar.
        """
        if hasattr(self.ui, "title_bar"):
            self.ui.title_bar.show()
        try:
            from steempeg.ui.window_chrome import refresh_windows_edge_resize

            refresh_windows_edge_resize(self.ui)
        except Exception:
            pass
        # Soft-redraw during the switch can flash Aero chrome at the edges.
        self.ui._suppress_dwm_ghost_timer = True
        _fstrace("EXIT window state restore start")
        exit_immersive_chrome(self.ui)
        _fstrace("EXIT window state restore done")
        # showMaximized re-adds the native Aero caption for a frame or two.
        self._reassert_frameless_caption()
        if hasattr(self.ui, "title_bar"):
            self.ui.title_bar.sync_window_state()

    def _exit_immersive_mode(self):
        """Restore UI atomically with zero shrink-then-grow or native HWND race."""
        is_t = getattr(self, 'is_theater', False)
        _fstrace("EXIT begin (theatre=%s)", is_t)

        # Hide floating overlays FIRST before touching title bar or window chrome.
        self._hide_immersive_esc_hint()
        if hasattr(self, 'fs_timer'):
            self.fs_timer.stop()
        self._set_fullscreen_cursor_hidden(False)
        if hasattr(self, 'player_footer_frame'):
            self.player_footer_frame.hide()

        self._freeze_mpv_surface(True, hold_frame=True)
        self._show_immersive_transition_cover()
        self._set_shell_paint_frozen(True)
        self.ui._suppress_dwm_ghost_timer = True
        ghost_timer = getattr(self.ui, "_dwm_ghost_timer", None)
        if ghost_timer is not None:
            ghost_timer.stop()
        set_window_transitions(self.ui, False)
        self._set_hide_watcher_suppressed(True)

        # Back to the windowed state FIRST so every panel lays out once at final size.
        self._restore_windowed_chrome()

        self._set_left_library_panel_visible(not is_t)

        if hasattr(self.ui, 'btn_start'):
            bw = self.ui.btn_start.parentWidget()
            if bw and "Splitter" not in type(bw).__name__ and bw.objectName() != "centralwidget":
                bw.setVisible(not is_t)
        footer = getattr(self, "_footer_mega_pill", None)
        if footer is not None:
            footer.setVisible(not is_t)
        if hasattr(self, "apply_desktop_shell_tools_placement"):
            self.apply_desktop_shell_tools_placement()
        else:
            if hasattr(self.ui, 'btn_about'):
                self.ui.btn_about.setVisible(not is_t)
            if hasattr(self.ui, 'btn_update_check'):
                self.ui.btn_update_check.setVisible(not is_t)
            if hasattr(self.ui, 'btn_settings'):
                self.ui.btn_settings.setVisible(not is_t)

        if hasattr(self, 'player_header_frame'):
            self.player_header_frame.show()
        if hasattr(self.ui, 'main_splitter'):
            self._set_splitter_handle_visible(self.ui.main_splitter, not is_t)
        if hasattr(self, 'main_v_splitter'):
            self._set_splitter_handle_visible(self.main_v_splitter, not is_t)

        if hasattr(self, 'top_v_wrap') and self.top_v_wrap.layout():
            margin_bottom = 0 if is_t else 10
            self.top_v_wrap.layout().setContentsMargins(0, 0, 0, margin_bottom)
        if hasattr(self, 'video_wrapper'):
            from steempeg.ui import ui_theme as ut

            self.video_wrapper.setStyleSheet(ut.player_video_wrapper_stylesheet())

        main_layout = self.ui.layout()
        if main_layout and hasattr(self, 'original_main_margins'):
            main_layout.setContentsMargins(self.original_main_margins)

        right_layout = self.ui.right_panel.layout()
        if right_layout and hasattr(self, 'original_right_margins'):
            right_layout.setContentsMargins(self.original_right_margins)
            right_layout.setSpacing(getattr(self, 'original_right_spacing', 8))

        if hasattr(self, "sync_player_wrap_insets"):
            self.sync_player_wrap_insets(theater=is_t)

        restore_content_insets(self.ui)

        _fstrace("EXIT footer reparent start")
        footer = self.player_footer_frame
        footer.setWindowFlags(Qt.WindowType.Widget)
        footer.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        footer.setParent(self.ui.right_panel)
        footer.clearMask()
        footer.setMinimumWidth(0)
        footer.setMaximumWidth(16777215)
        footer.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Maximum)

        idx = getattr(self, 'controls_layout_index', -1)
        target_layout = getattr(self, 'top_v_wrap', self.ui.right_panel).layout()
        if target_layout and idx >= 0:
            target_layout.insertWidget(idx, footer)
        elif target_layout:
            target_layout.addWidget(footer)

        footer.setObjectName("HudFrame")
        from steempeg.ui.design_tokens import with_tooltip_style
        from steempeg.ui import ui_theme as ut

        footer.setStyleSheet(with_tooltip_style(ut.player_footer_stylesheet()))
        if hasattr(self, "_apply_playback_button_styles"):
            self._apply_playback_button_styles()
        if hasattr(self, "_refresh_player_footer_chrome"):
            self._refresh_player_footer_chrome()
        # Show footer while the shell is still frozen so top_v_wrap computes its
        # final height once (no second jump after uncover).
        footer.show()

        _fstrace("EXIT footer reparent done")
        v_container = getattr(self.ui, 'video_container', None)
        if v_container:
            v_container.setMinimumSize(1, 1)
            v_container.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self._exit_immersive_layout(is_t)

        if is_t or getattr(self, "_portable_shell", False):
            if hasattr(self, "_hide_right_h_splitter_handle"):
                self._hide_right_h_splitter_handle()
            if hasattr(self.ui, "main_splitter"):
                self._set_splitter_handle_visible(self.ui.main_splitter, False)
            if hasattr(self, "main_v_splitter"):
                self._set_splitter_handle_visible(self.main_v_splitter, False)
        else:
            self._restore_right_h_splitter_handle()
            try:
                from steempeg.ui.portable_splitter_reveal import (
                    ensure_right_h_handle_chrome,
                )

                ensure_right_h_handle_chrome(self)
            except Exception:
                pass

        if not is_t:
            if hasattr(self, 'bottom_v_wrap'):
                self.bottom_v_wrap.show()
            if hasattr(self.ui, 'settings_tabs'):
                self.ui.settings_tabs.show()
            if hasattr(self, 'neo_wrapper'):
                self.neo_wrapper.show()
            if hasattr(self.ui, 'frame_status'):
                self.ui.frame_status.show()
            if hasattr(self, 'render_dashboard'):
                self.render_dashboard.show()
            if hasattr(self, '_sync_library_mode_chrome'):
                self._sync_library_mode_chrome()

        if hasattr(self, 'btn_fullscreen'):
            self.btn_fullscreen.clearFocus()
            QApplication.postEvent(self.btn_fullscreen, QEvent(QEvent.Type.Leave))
        if hasattr(self, 'btn_theater'):
            self.btn_theater.clearFocus()
            QApplication.postEvent(self.btn_theater, QEvent(QEvent.Type.Leave))
        self._set_hide_watcher_suppressed(False)
        try:
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_tools_placement,
            )

            sync_trim_tools_placement(self)
        except Exception:
            pass

        _fstrace("EXIT panels restored, activating layouts")
        self._activate_window_layouts()
        self._sync_mpv_transition_geometry()

        gen = getattr(self, '_immersive_cover_gen', 0)
        if sys.platform == "win32":
            self._finish_exit_uncover(gen)
        else:
            QTimer.singleShot(80, lambda g=gen: self._finish_exit_uncover(g))

    def _finish_exit_uncover(self, gen: int, first_exit: bool = False) -> None:
        if getattr(self, '_immersive_cover_gen', 0) != gen:
            self._freeze_mpv_surface(False)
            self._set_shell_paint_frozen(False)
            return
        try:
            if hasattr(self.ui, "title_bar") and self.ui.title_bar.isVisible():
                self.ui.title_bar.sync_window_state()
                self.ui.title_bar.update()
            self._activate_window_layouts()
            self._sync_mpv_transition_geometry()
        finally:
            self._fullscreen_exit_settled = True
            self.ui._suppress_dwm_ghost_timer = False
            set_window_transitions(self.ui, True)
            self._set_shell_paint_frozen(False)
            if self.ui.isVisible():
                self.ui.repaint()
            self._freeze_mpv_surface(False)
            if not getattr(self, "is_theater", False) and not getattr(
                self, "is_fullscreen", False
            ):
                try:
                    from steempeg.ui.portable_splitter_reveal import (
                        ensure_right_h_handle_chrome,
                    )

                    ensure_right_h_handle_chrome(self)
                except Exception:
                    self._restore_right_h_splitter_handle()
            try:
                from steempeg.ui.player.controls.adaptive_trim_tools import (
                    schedule_sync_trim_tools_placement,
                )

                schedule_sync_trim_tools_placement(self)
            except Exception:
                pass
            wrapper = getattr(self, "mpv_wrapper", None)
            if wrapper is not None and hasattr(wrapper, "force_geometry_refresh"):
                QTimer.singleShot(0, wrapper.force_geometry_refresh)
            self._hide_immersive_transition_cover()
            _fstrace("EXIT complete (atomic)")

    def toggle_fullscreen(self):
        """Immersive player mode: hide chrome inside the current window (no showFullScreen)."""
        
        if getattr(self, 'fullscreen_lock', False): return
        self.fullscreen_lock = True
        QTimer.singleShot(200, lambda: setattr(self, 'fullscreen_lock', False))

        self.is_fullscreen = not getattr(self, 'is_fullscreen', False)
        if hasattr(self, "_apply_fullscreen_button_icon"):
            self._apply_fullscreen_button_icon(fullscreen=self.is_fullscreen)

        if self.is_fullscreen:
            _fstrace("ENTER begin")
            self._freeze_mpv_surface(True, hold_frame=True)
            # Mask only when user explicitly re-enabled the grey cover in Settings.
            self._show_immersive_transition_cover()

            came_from_theater = getattr(self, 'is_theater', False)
            if came_from_theater:
                self.is_theater = False
                if hasattr(self, "_apply_theater_button_icon"):
                    self._apply_theater_button_icon(closed=False)
                elif hasattr(self, 'btn_theater'):
                    icon_path = get_resource_path("theatremode.png")
                    if os.path.exists(icon_path):
                        self.btn_theater.setIcon(QIcon(icon_path))
                    else:
                        self.btn_theater.setText("🎦")
                    if hasattr(self, "_sync_chrome_button_icon_size"):
                        self._sync_chrome_button_icon_size(self.btn_theater)

            self._set_hide_watcher_suppressed(True)
            self._save_immersive_splitter_sizes()

            if came_from_theater and not getattr(self, "_portable_shell", False):
                if hasattr(self, '_pre_theater_main_sizes'):
                    self._immersive_main_splitter_sizes = list(self._pre_theater_main_sizes)
                if hasattr(self, '_pre_theater_v_sizes'):
                    self._immersive_v_splitter_sizes = list(self._pre_theater_v_sizes)
                if hasattr(self, '_pre_theater_h_sizes'):
                    self._immersive_h_splitter_sizes = list(self._pre_theater_h_sizes)
                pre_w = int(getattr(self, "_pre_theater_right_handle_width", 0) or 0)
                self._immersive_right_h_handle_width = pre_w if pre_w > 0 else 6
                self._immersive_right_h_handle_visible = bool(
                    getattr(self, "_pre_theater_right_handle_visible", True)
                )
            elif came_from_theater and getattr(self, "_portable_shell", False):
                self._immersive_right_h_handle_width = 0
                self._immersive_right_h_handle_visible = False
            elif hasattr(self, 'right_h_splitter'):
                self._save_right_h_splitter_handle(
                    '_immersive_right_h_handle_width',
                    '_immersive_right_h_handle_visible',
                )

            # Freeze paints and disable native transitions BEFORE changing chrome.
            self._set_shell_paint_frozen(True)
            self.ui._suppress_dwm_ghost_timer = True
            ghost_timer = getattr(self.ui, "_dwm_ghost_timer", None)
            if ghost_timer is not None:
                ghost_timer.stop()
            set_window_transitions(self.ui, False)
            self._enter_immersive_chrome()

            # Hide ALL old and NEW panels
            self._set_left_library_panel_visible(False)
            if hasattr(self.ui, 'settings_tabs'): self.ui.settings_tabs.hide()
            if hasattr(self, 'neo_wrapper'): self.neo_wrapper.hide()
            if hasattr(self.ui, 'frame_status'): self.ui.frame_status.hide()
            if hasattr(self, 'player_header_frame'): self.player_header_frame.hide()
            if hasattr(self, 'render_dashboard'): self.render_dashboard.hide()

            if hasattr(self.ui, 'btn_start'):
                bw = self.ui.btn_start.parentWidget()
                if bw and "Splitter" not in type(bw).__name__ and bw.objectName() != "centralwidget": bw.hide()
            footer = getattr(self, "_footer_mega_pill", None)
            if footer is not None:
                footer.hide()
            if hasattr(self, "apply_desktop_shell_tools_placement"):
                self.apply_desktop_shell_tools_placement()
            else:
                if hasattr(self.ui, 'btn_about'): self.ui.btn_about.hide()
                if hasattr(self.ui, 'btn_update_check'): self.ui.btn_update_check.hide()
                if hasattr(self.ui, 'btn_settings'): self.ui.btn_settings.hide()

            if hasattr(self.ui, 'main_splitter'):
                self._set_splitter_handle_visible(self.ui.main_splitter, False)
            if hasattr(self, 'main_v_splitter'):
                self._set_splitter_handle_visible(self.main_v_splitter, False)

            if hasattr(self, 'bottom_v_wrap'):
                self.bottom_v_wrap.hide()

            if hasattr(self, 'top_v_wrap') and self.top_v_wrap.layout():
                self.top_v_wrap.layout().setContentsMargins(0, 0, 0, 0)

            if hasattr(self, 'video_wrapper'):
                from steempeg.ui import ui_theme as ut

                self.video_wrapper.setStyleSheet(
                    ut.player_video_wrapper_stylesheet(
                        background="black", chrome_outline=False
                    )
                )

            if self._is_player_idle_placeholder():
                self._park_mpv_embed_when_not_showing()

            main_layout = self.ui.layout()
            if main_layout:
                self.original_main_margins = main_layout.contentsMargins()
                main_layout.setContentsMargins(0, 0, 0, 0)

            right_layout = self.ui.right_panel.layout()
            if right_layout:
                self.original_right_margins = right_layout.contentsMargins()
                self.original_right_spacing = right_layout.spacing()
                right_layout.setContentsMargins(0, 0, 0, 0)
                right_layout.setSpacing(0)

            if hasattr(self, 'right_content_wrap') and self.right_content_wrap.layout():
                self.right_content_wrap.layout().setContentsMargins(0, 0, 0, 0)

            collapse_content_insets(self.ui)

            self._enter_immersive_layout()
            if hasattr(self, 'right_h_splitter'):
                self._hide_right_h_splitter_handle()

            # Detach player_footer_frame BEFORE activating layouts so video fills
            # the whole monitor in a single pass.
            self.player_footer_frame.hide()
            self.player_footer_frame.setParent(self.ui)
            self.player_footer_frame.setWindowFlags(
                Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            )
            self.player_footer_frame.setObjectName("HudFrame")
            from steempeg.ui.design_tokens import with_tooltip_style
            self.player_footer_frame.setStyleSheet(with_tooltip_style("""
                QFrame#HudFrame {
                    background-color: rgba(25, 25, 25, 200);
                    border-radius: 16px;
                    border: none;
                }
                QFrame#HudFrame QPushButton, QFrame#HudFrame QToolButton {
                    background-color: transparent;
                    border: none;
                }
            """))
            _fstrace("ENTER footer promoted to floating HUD")

            self._activate_window_layouts()
            self._sync_mpv_transition_geometry()

            if sys.platform == "win32":
                self._finish_fullscreen_enter()
            else:
                QTimer.singleShot(80, self._finish_fullscreen_enter)
            
        else:
            # Fullscreen enter clears is_theater; portable must land back in theatre.
            # Re-flag it *before* the exit runs: otherwise the exit takes the desktop
            # restore path and re-shows every dock for a frame before the theatre
            # shell hides them again. Setting it here also lets
            # apply_portable_theatre_shell skip toggle_theater_mode, whose
            # pre-theatre splitter snapshot would capture the collapsed sizes.
            if getattr(self, "_portable_shell", False):
                self.is_theater = True
            self._exit_immersive_mode()
            if getattr(self, "_portable_shell", False):
                QTimer.singleShot(0, self.apply_portable_theatre_shell)

    def align_fullscreen_hud(self):
        """ Calculates global coordinates and aligns the floating panel. """
        if not getattr(self, 'is_fullscreen', False) or not hasattr(self, 'player_footer_frame'):
            return

        footer = self.player_footer_frame
        footer.adjustSize()
        w = self.ui.width()
        h = self.ui.height()
        footer_h = max(footer.sizeHint().height(), footer.size().height(), 120)

        # Get the global coordinates of the window itself.
        global_pos = self.ui.mapToGlobal(self.ui.rect().topLeft())

        hud_w = max(320, w - 80)
        hud_x = global_pos.x() + 40
        hud_y = global_pos.y() + h - footer_h - 15

        # Place the glass shard exactly in the center.
        footer.setGeometry(hud_x, hud_y, hud_w, footer_h)

        # Apply the rounding mask BEFORE showing so square corners never flash.
        path = QPainterPath()
        path.addRoundedRect(0.0, 0.0, float(hud_w), float(footer_h), 16.0, 16.0)
        region = QRegion(path.toFillPolygon().toPolygon())
        footer.setMask(region)
        footer.show()
        footer.raise_()

    def hide_floating_overlays(self) -> None:
        """Hide Tool/ToolTip chrome that does not follow main-window minimize.

        Buffering pill and screenshot toast are separate top-level windows so
        they don't recompose over mpv — but that also means they linger on the
        desktop when the shell is minimized. Call this from MainWindow state/hide.
        """
        overlay = getattr(self, "_buffering_overlay", None)
        if overlay is not None:
            overlay.hide_loading()
        self._playback_loading_active = False
        self._playback_recover_at = None
        self._hide_screenshot_toast()
        hover = getattr(self, "_queue_hover", None)
        if hover is not None and getattr(hover, "conceal", None) is not None:
            try:
                if hover.is_enabled() and hover.is_revealed():
                    hover.conceal(animated=False)
            except RuntimeError:
                pass
        # Timeline hover Tools are owned by the shell — hide on focus loss so a
        # leftover tip cannot re-stack Steempeg over Explorer.
        tl = getattr(self, "custom_timeline", None)
        if tl is not None:
            try:
                canvas = getattr(tl, "canvas", None)
                if canvas is not None and hasattr(canvas, "dismiss_hover_tools"):
                    canvas.dismiss_hover_tools()
                else:
                    pw = getattr(tl, "preview_widget", None)
                    if pw is not None:
                        pw.hide()
                    tip = getattr(canvas, "text_tooltip", None) if canvas else None
                    if tip is None:
                        tip = getattr(tl, "text_tooltip", None)
                    if tip is not None:
                        tip.hide()
            except RuntimeError:
                pass

    def _main_shell_is_minimized(self) -> bool:
        ui = getattr(self, "ui", None)
        try:
            return ui is not None and (ui.isMinimized() or not ui.isVisible())
        except RuntimeError:
            return True

    def hide_hud_on_minimize(self, state):

        # Floating Tools (Buffering / toast) must die the instant we lose focus —
        # otherwise a late show() mid Explorer-open re-stacks Steempeg on top.
        if state != Qt.ApplicationState.ApplicationActive:
            self.hide_floating_overlays()
            overlay = getattr(self, "_buffering_overlay", None)
            if overlay is not None and hasattr(overlay, "note_foreground_lost"):
                try:
                    overlay.note_foreground_lost()
                except RuntimeError:
                    pass
            if sys.platform == "win32":
                try:
                    from steempeg.infra.window_focus import on_shell_lost_foreground

                    on_shell_lost_foreground(self.ui)
                except Exception:
                    pass

       # This matters to us ONLY if we are in fullscreen mode.
        if not getattr(self, 'is_fullscreen', False):
            return
            
        # If the program was minimized (Win+D) or you switched to another window (Alt-Tab)
        if state != Qt.ApplicationState.ApplicationActive:
            if hasattr(self, 'player_footer_frame'):
                self.player_footer_frame.hide()
        
        # If you switched away from the app and returned to it
        else:
            if hasattr(self, 'player_footer_frame'):
                self.player_footer_frame.show()
                # Force-wake the panel so it doesn't end up in a coma!
                if hasattr(self, 'wake_up_fullscreen_controls'):
                    self.wake_up_fullscreen_controls()

    def wake_up_fullscreen_controls(self):
        """ Restores mouse arrow visibility and maps HUD controls layer on motion. """
        
        if not getattr(self, 'is_fullscreen', False): 
            return
            
        # If the program is minimized (Win+D) or we are currently Alt-Tabbing, completely ignore any mouse attempts to wake up the interface!
        if QApplication.instance().applicationState() != Qt.ApplicationState.ApplicationActive:
            return

        # Do not raise the floating HUD over an open QMenu — both are stays-on-top
        # Tool/Popup windows; a late raise_() buries the menu visually while the
        # popup grab still delivers clicks (invisible but clickable).
        popup = QApplication.activePopupWidget()
        tl = getattr(self, "custom_timeline", None)
        canvas = getattr(tl, "canvas", None) if tl is not None else None
        menu_open = popup is not None or (
            canvas is not None and getattr(canvas, "_context_menu_open", False)
        )
        
        self._set_fullscreen_cursor_hidden(False)
        if hasattr(self, 'player_footer_frame'):
            if self.player_footer_frame.isHidden():
                # Align on the way in only: a freshly re-flagged Tool window would
                # otherwise flash at its layout-derived full width. On plain mouse
                # motion the HUD is already placed — leave its geometry alone.
                self.align_fullscreen_hud()
            self.player_footer_frame.show()
            if not menu_open:
                self.player_footer_frame.raise_()
            elif popup is not None:
                popup.raise_()
        # Same as desktop with a clip playing — auto-hide the bar. Idle (no clip)
        # keeps the floating HUD up: it is the only exit affordance on a gray canvas.
        if self._is_player_idle_placeholder():
            if hasattr(self, 'fs_timer'):
                self.fs_timer.stop()
            return
        self.fs_timer.start()           

    def sleep_fullscreen_controls(self):
        """ Completely terminates cursor rendering and hides controls layer after 3 seconds of stagnation. """
        if not getattr(self, 'is_fullscreen', False): return
        if self._is_player_idle_placeholder():
            # Do not blank the cursor / hide the bar — matches desktop expectation
            # that the player chrome stays present when nothing is loaded.
            if hasattr(self, 'player_footer_frame'):
                self.player_footer_frame.show()
                self.player_footer_frame.raise_()
            self._set_fullscreen_cursor_hidden(False)
            return

        # Marker / timeline QMenu (and any other popup) lives outside the HUD
        # Tool window — underMouse() is false while the cursor is on the menu,
        # and hiding the HUD would tear the menu down mid-interaction.
        # Also honor the canvas flag: on some Win32 stacks activePopupWidget()
        # can briefly miss a Tool-parented QMenu while it is still exec()'ing.
        if QApplication.activePopupWidget() is not None:
            self.fs_timer.start()
            return
        tl = getattr(self, "custom_timeline", None)
        canvas = getattr(tl, "canvas", None) if tl is not None else None
        if canvas is not None and getattr(canvas, "_context_menu_open", False):
            self.fs_timer.start()
            return
        
        if hasattr(self, 'player_footer_frame') and self.player_footer_frame.underMouse():
            self.fs_timer.start() 
            return
            
        self._set_fullscreen_cursor_hidden(True)
        if hasattr(self, 'player_footer_frame'):
            self.player_footer_frame.hide()

        QToolTip.hideText()

    def _fullscreen_cursor_widgets(self):
        """Surfaces whose own cursor would keep an arrow after the bar hides."""
        widgets = []
        ui = getattr(self, "ui", None)
        if ui is not None:
            widgets.append(ui)
            container = getattr(ui, "video_container", None)
            if container is not None:
                widgets.append(container)
        for name in ("mpv_screen", "aspect_frame", "video_wrapper"):
            widget = getattr(self, name, None)
            if widget is not None:
                widgets.append(widget)
        return widgets

    def _set_fullscreen_cursor_hidden(self, hidden: bool) -> None:
        """Hide the pointer with the fullscreen bar, and bring it back on motion.

        ``ui.setCursor(BlankCursor)`` never reaches the embedded mpv window, so
        the arrow stayed over the picture after the bar faded. The override
        covers Qt chrome; mpv is told to keep its own cursor hidden until the
        pointer moves.
        """
        hidden = bool(hidden)
        for widget in self._fullscreen_cursor_widgets():
            try:
                if hidden:
                    widget.setCursor(Qt.CursorShape.BlankCursor)
                else:
                    widget.unsetCursor()
            except RuntimeError:
                pass
        ui = getattr(self, "ui", None)
        if ui is not None and not hidden:
            try:
                ui.setCursor(Qt.CursorShape.ArrowCursor)
            except RuntimeError:
                pass

        app = QApplication.instance()
        if app is not None:
            try:
                top = app.overrideCursor()
                top_blank = (
                    top is not None and top.shape() == Qt.CursorShape.BlankCursor
                )
                if hidden and not top_blank:
                    app.setOverrideCursor(Qt.CursorShape.BlankCursor)
                    self._fs_cursor_override = True
                elif not hidden and getattr(self, "_fs_cursor_override", False):
                    if top_blank:
                        app.restoreOverrideCursor()
                    self._fs_cursor_override = False
            except RuntimeError:
                self._fs_cursor_override = False

        player = getattr(self, "player", None)
        if player is not None:
            try:
                player["cursor-autohide"] = "always" if hidden else "no"
            except Exception:
                pass
        if sys.platform == "win32":
            try:
                import ctypes

                user32 = ctypes.windll.user32
                if hidden:
                    user32.SetCursor(None)
                else:
                    user32.LoadCursorW.restype = ctypes.c_void_p
                    user32.LoadCursorW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
                    user32.SetCursor(user32.LoadCursorW(None, 32512))
            except Exception:
                pass

    def _reap_timeline_thumb_thread(self, thread) -> None:
        """Drop a finished batch thread from the keep-alive list (safe to GC)."""
        dying = getattr(self, "_dying_thumb_threads", None)
        if not dying:
            return
        try:
            dying.remove(thread)
        except ValueError:
            pass

    def _stop_timeline_thumb_batch(self) -> None:
        thread = getattr(self, "thumb_thread", None)
        if not thread:
            return
        try:
            thread.finished_generation.disconnect(self._on_timeline_thumb_batch_done)
        except (TypeError, RuntimeError):
            pass
        thread.stop()
        # Non-blocking cancel must NOT drop the only Python ref while QThread is
        # still running — Qt aborts in Qt6Core (0xc0000409 / BEX64) on destroy.
        # Keep a strong ref until finished; see ThumbnailBatchThread.stop().
        dying = getattr(self, "_dying_thumb_threads", None)
        if dying is None:
            dying = []
            self._dying_thumb_threads = dying
        if thread not in dying:
            dying.append(thread)
            try:
                thread.finished.connect(
                    lambda t=thread: self._reap_timeline_thumb_thread(t)
                )
            except (TypeError, RuntimeError):
                pass
        if not thread.isRunning():
            self._reap_timeline_thumb_thread(thread)
        self.thumb_thread = None

    def _on_timeline_thumb_batch_done(self, thumb_dir: str) -> None:
        sender = self.sender()
        if sender is not getattr(self, "thumb_thread", None):
            logging.debug("Ignored stale thumb batch completion for %s", thumb_dir)
            return
        if getattr(sender, "_cancelled", False):
            return
        expected = getattr(sender, "mpd_path", "")
        current = ""
        sniper_src = ""
        if hasattr(self, "custom_timeline"):
            current = getattr(self.custom_timeline, "current_video_path", "") or ""
            sniper_src = getattr(self.custom_timeline, "sniper_source_path", "") or current
        norm = PreviewSniperWorker._norm_media_path
        if norm(expected) not in (norm(current), norm(sniper_src)):
            logging.debug(
                "Ignored thumb batch for wrong clip (got %s, playing %s)",
                expected, current,
            )
            return
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.thumb_dir = thumb_dir
            expected_src = getattr(sender, "mpd_path", "") or ""
            if expected_src and hasattr(self.custom_timeline, "canvas"):
                self.custom_timeline.canvas._thumb_dir_media_path = (
                    PreviewSniperWorker._norm_media_path(expected_src)
                )

    def _start_timeline_thumb_batch(self, abs_path: str, duration_sec: float) -> None:
        if getattr(self, "_is_closing", False):
            return
        if duration_sec < 1.0:
            self._stop_timeline_thumb_batch()
            if hasattr(self, "custom_timeline"):
                self.custom_timeline.thumb_dir = None
            return
        if getattr(self, "_is_rendering", False) or getattr(self, "_queue_batch_active", False):
            self._deferred_thumb_batch_after_render = (abs_path, float(duration_sec))
            self._stop_timeline_thumb_batch()
            return

        thread = getattr(self, "thumb_thread", None)
        if (thread is not None and thread.isRunning() and thread.mpd_path == abs_path
                and thread.duration_sec == duration_sec and not thread._cancelled):
            return
        batch_key = (
            getattr(self, "_media_switch_gen", 0),
            abs_path,
            round(float(duration_sec), 3),
        )
        if (
            getattr(self, "_thumb_batch_started_key", None) == batch_key
            and thread is not None
            and not getattr(thread, "_cancelled", False)
        ):
            return
        self._thumb_batch_started_key = batch_key
        self._stop_timeline_thumb_batch()

        self.thumb_thread = ThumbnailBatchThread(abs_path, duration_sec, interval=3)
        if hasattr(self, "custom_timeline"):
            self.custom_timeline.thumb_dir = self.thumb_thread.thumb_dir
            if hasattr(self.custom_timeline, "canvas"):
                self.custom_timeline.canvas._thumb_dir_media_path = (
                    PreviewSniperWorker._norm_media_path(abs_path)
                )
        self.thumb_thread.finished_generation.connect(self._on_timeline_thumb_batch_done)
        self.thumb_thread.start()

    def _maybe_start_thumbs_after_quality(self, clip_path: str) -> None:
        """Kick timeline batch once Source Info has duration (open path defers it)."""
        if self._norm_clip_path_key(clip_path) != self._norm_clip_path_key(
            getattr(self, "_preview_clip_path", None)
        ):
            return
        if getattr(self, "_is_switching", False):
            return
        clip_dur = float(getattr(self, "current_clip_duration_sec", 0) or 0)
        if clip_dur < 1.0:
            return
        play_path = getattr(self, "_current_play_abs_path", None) or getattr(
            self, "_current_mpd_abs_path", None
        )
        abs_path = getattr(self, "_current_mpd_abs_path", None) or play_path
        if not play_path:
            return
        from steempeg.core.dash.mpd_playback import host_libmpv_needs_mpd_bridge

        thumb_src = play_path
        if (
            host_libmpv_needs_mpd_bridge()
            and abs_path
            and str(abs_path).lower().endswith(".mpd")
        ):
            thumb_src = abs_path
        self._start_timeline_thumb_batch(thumb_src, clip_dur)
