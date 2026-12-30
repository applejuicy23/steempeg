"""MPV lifecycle, Linux embed surface prep, stall/buffering detection, play/pause, volume, speed."""
from __future__ import annotations

from steempeg.infra.logging import get_media_logger, make_mpv_log_handler
import logging
import os
import subprocess
import sys
import threading
import time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication
from steempeg.infra.paths import get_resource_path
from steempeg.ui.pro_appearance import playback_transport_icon


class PlayerPlaybackSurfaceMixin:
    """Mixin slice extracted from ``steempeg.ui.player.controller.PlayerMixin``."""

    def _discard_dead_linux_mpv(self) -> None:
        """Drop a ShutdownError'd libmpv handle so the next ensure recreates it."""
        player = getattr(self, "player", None)
        if player is None:
            return
        try:
            player.terminate()
        except Exception:
            pass
        self.player = None
        self._linux_mpv_vo_attached = False

    def _mpv_core_alive(self) -> bool:
        player = getattr(self, "player", None)
        if player is None:
            return False
        try:
            # Touches the core; raises ShutdownError when dead.
            _ = player.path
            return True
        except Exception:
            return False

    def _ensure_linux_mpv_vo(self) -> bool:
        """Create libmpv on Linux at first play (never at app startup).

        Prefer ``wid`` embed + ``vo=gpu`` with ``gpu-context=x11egl`` when the
        loaded libmpv talks to a real GPU (system NVIDIA/Mesa). Homebrew-linked
        libmpv pulls brew Mesa → llvmpipe / black embed, so fall back to ``x11``
        then ``xv`` there. ``vo=xv`` is last resort — mpv itself warns it looks bad.
        Set ``STEEMPEG_MPV_EXTERNAL=1`` to force a separate mpv window instead.
        """
        if sys.platform == "win32":
            return True

        import mpv as _mpv

        if getattr(self, "player", None) is not None and not self._mpv_core_alive():
            logging.warning("Linux mpv core dead — recreating")
            self._discard_dead_linux_mpv()

        soft = os.environ.get("STEEMPEG_SOFT_VIDEO", "0") == "1"
        if soft:
            os.environ.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")
            os.environ.setdefault("GALLIUM_DRIVER", "llvmpipe")

        env_vo = (os.environ.get("STEEMPEG_VO") or "").strip()
        ao = (os.environ.get("STEEMPEG_AO") or "").strip() or ("null" if soft else "pulse")
        log_path = getattr(self, "current_mpv_log_file", None) or ""
        external = os.environ.get("STEEMPEG_MPV_EXTERNAL", "0") == "1"

        def _active_libmpv_path() -> str | None:
            cand = (os.environ.get("MPV_LIBRARY_PATH") or "").strip()
            if cand and os.path.isfile(cand):
                return os.path.realpath(cand)
            try:
                from steempeg.infra.libmpv_bootstrap import find_bundled_libmpv

                bundled = find_bundled_libmpv()
                if bundled:
                    return bundled
            except Exception:
                pass
            for path in (
                "/usr/lib64/libmpv.so.2",
                "/usr/lib/libmpv.so.2",
                "/usr/lib/x86_64-linux-gnu/libmpv.so.2",
            ):
                if os.path.isfile(path):
                    return os.path.realpath(path)
            return None

        def _lib_uses_brew_mesa(lib: str | None) -> bool:
            """True when *lib* resolves EGL/gallium via Homebrew (llvmpipe on NVIDIA)."""
            if not lib:
                return False
            try:
                out = subprocess.check_output(
                    ["ldd", lib], text=True, stderr=subprocess.DEVNULL
                )
            except (OSError, subprocess.CalledProcessError):
                return "linuxbrew" in lib
            return "linuxbrew" in out and (
                "libEGL" in out or "libgallium" in out or "mesa" in out.lower()
            )

        brew_mesa = _lib_uses_brew_mesa(_active_libmpv_path())
        if env_vo:
            vo_attempts = [env_vo]
        elif soft:
            vo_attempts = ["x11", "xv", "gpu", "null"]
        elif brew_mesa:
            # gpu → brew Mesa llvmpipe (black / melted CPU). Prefer x11 (cleaner) over xv.
            vo_attempts = ["x11", "xv"]
        else:
            vo_attempts = ["gpu", "x11", "xv"]

        if getattr(self, "player", None) is None:
            wid = None
            if not external and hasattr(self, "mpv_screen") and self.mpv_screen is not None:
                try:
                    # First create must not grab winId while the stack is on
                    # video_blank_frame — that parks the native child to 0x0 and
                    # NVIDIA/XWayland keeps a black surface while audio plays.
                    self._prepare_linux_embed_for_wid()
                    wid = int(self.mpv_screen.winId())
                except Exception as exc:
                    logging.warning("Linux mpv wid unavailable: %s", exc)

            modes = []
            if wid is not None:
                modes.append("embed")
            modes.append("external")

            last_exc = None
            from steempeg.ui.settings_prefs import (
                current_hwdec_preview,
                current_mpv_loglevel,
            )

            for mode in modes:
                for vo in vo_attempts:
                    # Legacy VOs + hwdec often paint garbage on XWayland; keep sw decode.
                    requested_hwdec = current_hwdec_preview()
                    hwdec = requested_hwdec
                    hwdec_reason = "settings"
                    if vo in ("xv", "x11") and hwdec != "no":
                        hwdec = "no"
                        hwdec_reason = "legacy_vo_no_hwdec"
                    elif mode == "embed" and vo == "gpu":
                        # Capability matrix: NVIDIA prop → software; Mesa/Deck → auto.
                        hwdec, hwdec_reason = self._linux_embed_gpu_hwdec(requested_hwdec)
                    opts = {
                        "panscan": 1.0,
                        "keepaspect": "no" if mode == "embed" else "yes",
                        "keep_open": "yes",
                        "loglevel": current_mpv_loglevel(),
                        "hwdec": hwdec,
                        "ao": ao,
                        "osc": "no",
                        "input_default_bindings": "no",
                        "input_vo_keyboard": "no",
                        "load_scripts": "no",
                        "vo": vo,
                    }
                    # wid= embed under XWayland: force x11egl so gpu does not pick
                    # a Wayland context that paints beside the Qt window.
                    # Deck pack also defaults QT_QPA_PLATFORM=xcb today.
                    if vo == "gpu":
                        opts["gpu_context"] = (
                            os.environ.get("STEEMPEG_GPU_CONTEXT") or "x11egl"
                        ).strip() or "x11egl"
                    opts["log_handler"] = make_mpv_log_handler("MPV")
                    if mode == "embed":
                        opts["wid"] = wid
                    else:
                        opts["force_window"] = "immediate"
                        opts["title"] = "Steempeg Player"
                    try:
                        self.player = _mpv.MPV(**opts)
                        try:
                            get_media_logger().info(
                                "MPV initialized: version=%s vo=%s mode=%s hwdec=%s",
                                getattr(self.player, "mpv_version", "") or "unknown",
                                vo,
                                mode,
                                hwdec,
                            )
                        except Exception:
                            pass
                        logging.info(
                            "Linux mpv created: vo=%s mode=%s hwdec=%s "
                            "(requested=%s reason=%s) brew_mesa=%s",
                            vo,
                            mode,
                            hwdec,
                            requested_hwdec,
                            hwdec_reason,
                            brew_mesa,
                        )
                        logging.info(
                            "Linux preview hwdec policy: requested=%s resolved=%s "
                            "reason=%s",
                            requested_hwdec,
                            hwdec,
                            hwdec_reason,
                        )
                        last_exc = None
                        break
                    except Exception as exc:
                        last_exc = exc
                        logging.warning(
                            "Linux mpv create failed vo=%s mode=%s: %s", vo, mode, exc
                        )
                        self.player = None
                if self.player is not None:
                    break

            if self.player is None:
                logging.error("Linux mpv create exhausted attempts: %s", last_exc)
                return False
            volume_control = getattr(self, "volume_control", None)
            if volume_control is not None:
                # The slider can change before Linux creates its first MPV core.
                self.set_vlc_volume(volume_control.slider.value())
            self._mpv_rubberband_player = self.player
            self._mpv_rubberband_active = False
            speed_control = getattr(self, "speed_control", None)
            if speed_control is not None and speed_control.slider.value() != 10:
                self.set_vlc_speed(speed_control.slider.value())
            self._install_linux_mpv_pointer_bindings()
            self._linux_mpv_vo_attached = True
            if hasattr(self, "_apply_saved_preview_quality_to_player"):
                self._apply_saved_preview_quality_to_player()
            return True

        if getattr(self, "_linux_mpv_vo_attached", False):
            return True
        self._linux_mpv_vo_attached = True
        return True

    @staticmethod
    def _linux_embed_gpu_hwdec(requested: str) -> tuple[str, str]:
        """Map Settings hwdec for ``vo=gpu`` + ``wid=`` embeds on Linux.

        See ``steempeg.infra.linux_gpu.resolve_linux_embed_gpu_hwdec``.
        Returns ``(hwdec, reason)``.
        """
        from steempeg.infra.linux_gpu import resolve_linux_embed_gpu_hwdec

        return resolve_linux_embed_gpu_hwdec(requested)

    def _prepare_linux_embed_for_wid(self) -> None:
        """Map ``video_container`` and give the native child a real size before winId.

        Open paths park the embed under ``video_blank_frame`` (0x0 + hide). Creating
        libmpv there on NVIDIA/XWayland yields a black surface for the whole first
        clip even though mpv reports frames — the next loadfile reconfig "fixes" it.
        """
        if sys.platform == "win32":
            return
        stack = getattr(self, "video_stack", None)
        container = getattr(getattr(self, "ui", None), "video_container", None)
        if stack is not None and container is not None:
            try:
                if stack.currentWidget() is not container:
                    stack.setCurrentWidget(container)
            except Exception:
                pass
        wrapper = getattr(self, "mpv_wrapper", None)
        if wrapper is not None:
            try:
                if hasattr(wrapper, "prepare_native_embed"):
                    wrapper.prepare_native_embed()
                wrapper._last_video_rect = None
                if hasattr(wrapper, "update_geometry"):
                    wrapper.update_geometry()
            except Exception:
                pass
        screen = getattr(self, "mpv_screen", None)
        if screen is not None:
            try:
                screen.show()
            except Exception:
                pass

    def _kick_linux_embed_surface(self) -> None:
        """Re-apply embed geometry after the stack shows ``video_container``."""
        if sys.platform == "win32":
            return
        wrapper = getattr(self, "mpv_wrapper", None)
        if wrapper is None or not hasattr(wrapper, "update_geometry"):
            return
        try:
            wrapper._last_video_rect = None
            wrapper.update_geometry()
            screen = getattr(self, "mpv_screen", None)
            if (screen is not None and screen.isVisible()
                    and screen.width() > 4 and screen.height() > 4
                    and QApplication.platformName() == "xcb"):
                from steempeg.ui.player.x11_embed import map_mpv_child

                mapped = map_mpv_child(int(screen.winId()))
                logging.debug("Linux embed reveal: mapped %s mpv child window(s)", mapped)
        except Exception as exc:
            logging.debug("Linux embed surface kick failed: %s", exc)

    def _clear_player_surface(self):
        """Stop mpv and return the player area to the empty placeholder.

        Does not touch library selection or the header — callers that need a full
        reset (close_current_clip) clear those separately.
        """
        self._force_pause = True
        self._eof_rewind_pending = 0
        self._restart_from_eof = False
        self._current_mpd_abs_path = None
        self._is_switching = False
        self._awaiting_first_frame = False
        self._pending_open_seek = None
        self._open_seek_timer_armed = False
        self._clear_remux_quality_hold()

        if hasattr(self, 'player') and self.player:
            self.player.pause = True
            try:
                self.player.stop()
                self.player.play("")
            except Exception:
                pass

        self._set_playback_loading(False)

        # Kill sniper / thumb batch here — clearing video_path alone left
        # background warm holding DASH .m4s (WinError 32 on delete).
        if hasattr(self, "_stop_timeline_thumb_batch"):
            self._stop_timeline_thumb_batch()

        if hasattr(self.ui, 'video_container'):
            self.ui.video_container.setStyleSheet("background-color: transparent; border: none;")

        if hasattr(self, 'custom_timeline'):
            if hasattr(self.custom_timeline, 'preview_widget'):
                self.custom_timeline.preview_widget.hide()
            if hasattr(self.custom_timeline, 'img_label'):
                self.custom_timeline.img_label.setPixmap(QPixmap())
            self.custom_timeline.thumb_dir = None
            self.custom_timeline.current_video_path = None
            if hasattr(self.custom_timeline, "_cancel_sniper_leave_warm"):
                try:
                    self.custom_timeline._cancel_sniper_leave_warm()
                except Exception:
                    pass
            if hasattr(self.custom_timeline, 'sniper'):
                sniper = self.custom_timeline.sniper
                if sniper is not None:
                    try:
                        sniper.kill_worker()
                    except Exception:
                        logging.debug("Sniper kill on clear failed", exc_info=True)
                    sniper.video_path = None

            preview_ctrl = getattr(self, "_trim_preview_controller", None)
            if preview_ctrl is not None:
                preview_ctrl.reset()
            prev_suppress = getattr(self, "_suppress_trim_state_side_effects", False)
            self._suppress_trim_state_side_effects = True
            try:
                self.custom_timeline.disable_trim_mode(record_undo=False, clear_history=True)
            finally:
                self._suppress_trim_state_side_effects = prev_suppress
            self.custom_timeline.set_vlc_time(0, False)
            self.custom_timeline.setEnabled(False)
            self.custom_timeline.set_duration(0)
            self.custom_timeline.force_jump(0)
            self.custom_timeline.canvas.markers.clear()
            if hasattr(self.custom_timeline.canvas, 'mode_segments'):
                self.custom_timeline.canvas.mode_segments = []
            if hasattr(self.custom_timeline.canvas, "notify_markers_changed"):
                self.custom_timeline.canvas.notify_markers_changed(animate=True)
            else:
                self.custom_timeline.canvas.update()

        if hasattr(self, 'video_stack') and hasattr(self, 'placeholder_frame'):
            self.video_stack.setCurrentWidget(self.placeholder_frame)
        self._park_mpv_embed_when_not_showing()

        if hasattr(self.ui, 'label_time'):
            self.ui.label_time.setText("00:00 / 00:00")

        if hasattr(self.ui, 'btn_play'):
            self._sync_play_button_icon(paused=True)

    def _park_mpv_embed_when_not_showing(self):
        """Hide the native mpv HWND while the stack shows placeholder/blank."""
        wrapper = getattr(self, 'mpv_wrapper', None)
        if wrapper is not None and hasattr(wrapper, '_park_mpv_screen'):
            wrapper._park_mpv_screen()
        elif hasattr(self, 'mpv_screen') and self.mpv_screen is not None:
            self.mpv_screen.hide()

    def _set_shell_paint_frozen(self, frozen: bool):
        """Hold the last painted frame while the shell is torn down / rebuilt.

        The alternative to the gray cover: with updates disabled the window keeps
        showing its last good frame, so the panel churn (footer vanishing, video
        container swallowing its strip and being pushed back) never reaches the
        screen — instead of replacing it with a flat rectangle.
        """
        if bool(getattr(self, '_shell_paint_frozen', False)) == bool(frozen):
            return
        self._shell_paint_frozen = bool(frozen)
        try:
            self.ui.setUpdatesEnabled(not frozen)
            # The HUD is a Tool window parented to the shell: freezing the shell
            # propagates down to it, but thawing does not come back up to a
            # top-level child — it would stay shown-but-never-painted.
            footer = getattr(self, 'player_footer_frame', None)
            if footer is not None:
                footer.setUpdatesEnabled(not frozen)
        except RuntimeError:
            return
        if frozen:
            # Watchdog — a raising step must never leave the shell unpainted.
            self._shell_paint_thaw_gen = getattr(self, '_shell_paint_thaw_gen', 0) + 1
            gen = self._shell_paint_thaw_gen
            QTimer.singleShot(2000, lambda g=gen: self._thaw_shell_paint_if(g))
        else:
            self.ui.update()

    def _thaw_shell_paint_if(self, gen: int):
        if getattr(self, '_shell_paint_thaw_gen', 0) != gen:
            return
        self._set_shell_paint_frozen(False)

    def _freeze_mpv_surface(self, frozen: bool, *, hold_frame: bool = False):
        """Hold the native embed still across an immersive or theatre transition."""
        wrapper = getattr(self, 'mpv_wrapper', None)
        if wrapper is None or not hasattr(wrapper, 'begin_transition'):
            return
        if frozen:
            player = (
                None
                if (not hold_frame or self._is_player_idle_placeholder())
                else getattr(self, "player", None)
            )
            try:
                wrapper.begin_transition(player=player, hide_surface=bool(hold_frame))
            except TypeError:
                wrapper.begin_transition()
        else:
            wrapper.end_transition()
            # Yellow trim ring is drawn on the embed — refresh once settled.
            if getattr(self, "_video_border_active", False):
                if hasattr(wrapper, "force_geometry_refresh"):
                    wrapper.force_geometry_refresh()
                ring = getattr(self, "_mpv_trim_ring_obj", None)
                if ring is not None and hasattr(ring, "refresh"):
                    ring.refresh()

    def _sync_mpv_transition_geometry(self) -> None:
        """Stage settled 16:9 geometry on the hidden native embed during a transition."""
        wrapper = getattr(self, 'mpv_wrapper', None)
        if wrapper is not None and hasattr(wrapper, 'sync_transition_geometry'):
            wrapper.sync_transition_geometry()

    def _on_video_stack_page_changed(self, _index: int = 0):
        """Keep native embed parked whenever video_container is not the top page."""
        stack = getattr(self, 'video_stack', None)
        container = getattr(self.ui, 'video_container', None) if hasattr(self, 'ui') else None
        if stack is None or container is None:
            return
        if stack.currentWidget() is not container:
            self._park_mpv_embed_when_not_showing()

    def _reset_player_placeholder_default(self):
        """Restore the idle Steempeg poster (centered logo, no game icon overlay)."""
        if not hasattr(self, 'place_logo') or not hasattr(self, 'place_text'):
            return
        # Use a pixmap only and clear any stylesheet image — mixing the two stacked a
        # stretched game icon behind the logo and left a square halo around it.
        from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap

        self.place_logo.setStyleSheet("background: transparent; border: none;")
        apply_square_icon(self.place_logo, app_logo_pixmap(80, dpr=1.0), 80)
        self.place_logo.show()
        self.place_text.setText("Please select a clip from the library")
        self.place_text.setStyleSheet(
            "color: #888888; font-size: 14px; font-weight: bold; margin-top: 15px;"
        )

    def _media_path_is_in_use(self, path: str) -> bool:
        """True if *path* (file or clip folder) is the active preview / playback."""
        if not path:
            return False
        norm = os.path.normpath(path)
        candidates = (
            getattr(self, "_preview_clip_path", None),
            getattr(self, "_active_play_media_path", None),
            getattr(self, "_rendered_media_path", None),
            getattr(self, "_current_mpd_abs_path", None),
            getattr(self, "_current_play_abs_path", None),
        )
        for candidate in candidates:
            if not candidate:
                continue
            cn = os.path.normpath(str(candidate))
            if cn == norm:
                return True
            # Clip folder ↔ file inside it (Steam clips, future screenshot folders, …)
            if cn.startswith(norm + os.sep) or norm.startswith(cn + os.sep):
                return True
        return False

    def _force_release_clip_file_handles(self, path: str) -> None:
        """Stop sniper / thumb batch / poster that may hold DASH files under *path*.

        Playback can look idle while PyAV background warm still has a ``.m4s`` open.
        """
        if hasattr(self, "_stop_timeline_thumb_batch"):
            self._stop_timeline_thumb_batch()
        if hasattr(self, "custom_timeline"):
            tl = self.custom_timeline
            if hasattr(tl, "_cancel_sniper_leave_warm"):
                try:
                    tl._cancel_sniper_leave_warm()
                except Exception:
                    pass
            sniper = getattr(tl, "sniper", None)
            if sniper is not None:
                try:
                    sniper.kill_worker()
                except Exception:
                    logging.debug("Sniper kill before delete failed", exc_info=True)
                sniper.video_path = None
        if hasattr(self, "_stop_clip_poster_backfill"):
            try:
                self._stop_clip_poster_backfill()
            except Exception:
                logging.debug("Poster backfill stop before delete failed", exc_info=True)

    def release_media_before_delete(self, path: str) -> bool:
        """Unload playback / decode workers so Windows can delete the clip folder.

        Always stops sniper + thumbs (phantom chunk locks). If *path* is the
        open / playing clip, also resets the player to the idle placeholder.
        Returns True when release work ran.
        """
        if not path:
            return False
        was_open = self._media_path_is_in_use(path)
        self._force_release_clip_file_handles(path)
        if was_open:
            self.close_current_clip()
        # Give mpv / PyAV a beat to drop file handles before the caller deletes.
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
        return True

    def release_media_before_delete_any(self, paths) -> bool:
        """Unload once if any of *paths* is the active preview / playback."""
        paths = list(paths or ())
        if not paths:
            return False
        # Always kill decode workers once — they may hold any of these folders.
        self._force_release_clip_file_handles(paths[0])
        for path in paths:
            if self._media_path_is_in_use(path):
                return self.release_media_before_delete(path)
        app = QApplication.instance()
        if app is not None:
            app.processEvents()
        return True

    def close_current_clip(self):
        """ Completely destroys the current clip and clears the interface. """
        self._close_desktop_queue_settings()
        # Explicit Close must always work — a stuck switch gate (or Dead export
        # that never finished opening) used to no-op the X forever.
        if getattr(self, "_is_switching", False) or getattr(
            self, "_awaiting_first_frame", False
        ):
            if hasattr(self, "_clear_preview_switch_gates"):
                self._clear_preview_switch_gates()
            else:
                self._is_switching = False
                self._awaiting_first_frame = False

        self._clear_player_surface()
        try:
            from steempeg.ui.player_zoom_chrome import reset_preview_zoom

            reset_preview_zoom(self)
        except Exception:
            pass
        # NOTE: clearSelection() leaves the *current* index intact, so the badge's
        # fallback (_current_preview_clip_path -> table.currentRow()) still resolved the
        # old clip and the badge never hid. Reset the current index too.
        if hasattr(self.ui, 'table_clips'):
            self.ui.table_clips.blockSignals(True)
            self.ui.table_clips.clearSelection()
            self.ui.table_clips.setCurrentCell(-1, -1)
            self.ui.table_clips.blockSignals(False)
        if hasattr(self, 'grid_clips'):
            self.grid_clips.blockSignals(True)
            self.grid_clips.clearSelection()
            self.grid_clips.setCurrentItem(None)
            self.grid_clips.blockSignals(False)
            # The QListWidget selection sits hidden under the custom ClipCard overlay,
            # so clearSelection() alone leaves the card's "selected" border drawn.
            # Repaint the cards to actually drop the highlight.
            if hasattr(self, '_sync_grid_card_visuals'):
                self._sync_grid_card_visuals()
        if hasattr(self, 'table_rendered'):
            self.table_rendered.blockSignals(True)
            self.table_rendered.clearSelection()
            self.table_rendered.setCurrentCell(-1, -1)
            self.table_rendered.blockSignals(False)
        if hasattr(self, 'grid_rendered'):
            self.grid_rendered.blockSignals(True)
            self.grid_rendered.clearSelection()
            self.grid_rendered.setCurrentItem(None)
            self.grid_rendered.blockSignals(False)
            if hasattr(self, '_sync_rendered_grid_card_visuals'):
                self._sync_rendered_grid_card_visuals()
        if hasattr(self, '_rendered_play_timer'):
            self._rendered_play_timer.stop()
        self._pending_rendered_play_path = None
        self._active_play_media_path = None
        self._rendered_media_path = None

        if hasattr(self, "set_player_header_clip_controls_visible"):
            self.set_player_header_clip_controls_visible(False)
        if hasattr(self, 'custom_text_label'):
            from steempeg.ui.player_header_layout import set_player_header_game_text

            set_player_header_game_text(
                self,
                "Select a clip to preview...",
                placeholder=True,
            )
        if hasattr(self, 'custom_icon_label'):
            from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap
            from steempeg.ui.icon_utils import apply_square_icon
            from steempeg.ui.player_header_layout import player_header_icon_px

            unknown = get_resource_path("unknown_icon.png")
            icon_px = player_header_icon_px(self)
            self.custom_icon_label.setStyleSheet("background: transparent; border: none;")
            src = QPixmap(unknown)
            shaped = (
                shaped_game_icon_pixmap(src, icon_px, ICON_SHAPE_CIRCLE)
                if not src.isNull()
                else None
            )
            apply_square_icon(self.custom_icon_label, shaped, icon_px)
        # Forget the previewed clip / queue selection so the top-right badge
        # ("Preview" / "In queue (N)") clears instead of lingering after close.
        self._preview_clip_path = None
        if hasattr(self, "_clear_queue_selection"):
            self._clear_queue_selection()
        else:
            self._selected_queue_job_id = None
        if hasattr(self, 'update_playback_badge'):
            self.update_playback_badge()
        if hasattr(self, 'update_clip_health_button'):
            self.update_clip_health_button()
        # Drop export dock when Screenshots (or rendered preview) no longer has a raw clip.
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()

        # GLOBAL WIPE OF ALL SETTINGS TABS (UI WIPE)
        # clean the Source Info tab
        if hasattr(self.ui, 'source_label'): self.ui.source_label.setText("Source: -")
        if hasattr(self.ui, 'orig_res_label'): self.ui.orig_res_label.setText("Original resolution: -")
        if hasattr(self.ui, 'label_vbitrate'): self.ui.label_vbitrate.setText("Video Bitrate: -")
        if hasattr(self.ui, 'label_abitrate'): self.ui.label_abitrate.setText("Audio Bitrate: -")
        if hasattr(self.ui, 'label_size'): self.ui.label_size.setText("Size: -")
        if hasattr(self.ui, 'label_duration'): self.ui.label_duration.setText("Time: -")
        if hasattr(self.ui, 'label_fps'): self.ui.label_fps.setText("FPS: -")

        # Hiding Copy Buttons
        if hasattr(self, 'btn_copy_src'): self.btn_copy_src.hide()
        if hasattr(self, 'btn_copy_loc'): self.btn_copy_loc.hide()

        # Cleaning Up Lists
        def clear_combo(name):
            if hasattr(self.ui, name):
                w = getattr(self.ui, name)
                w.blockSignals(True)
                w.clear()
                w.blockSignals(False)
                
        clear_combo('combo_quality')
        clear_combo('combo_fps')
        clear_combo('combo_bitrate')
        clear_combo('combo_audio_bitrate')

        # Hide the size slider
        if hasattr(self.ui, 'size_slider'): self.ui.size_slider.hide()
        if hasattr(self, 'size_container'): self.size_container.hide()

        # Clean Export Settings
        if hasattr(self.ui, 'input_filename'):
            self.ui.input_filename.blockSignals(True)
            self.ui.input_filename.clear()
            self.ui.input_filename.blockSignals(False)
            
        if hasattr(self.ui, 'label_short_summary'):
            if hasattr(self, "_sync_queue_player_and_dash_chrome"):
                self._sync_queue_player_and_dash_chrome()
            elif hasattr(self, 'reset_bottom_summary'):
                self.reset_bottom_summary()
        if hasattr(self.ui, 'label_detailed_summary'):
            # Queue card switches call close_current_clip mid-activate; skip the
            # placeholder so Final Render Details doesn't flash "Waiting…" over
            # the real summary (SummaryLabel also clears sync — see render_panel).
            if not getattr(self, "_loading_queue_job", False):
                self.ui.label_detailed_summary.setText("Waiting for clip selection...")
        if hasattr(self.ui, 'label_location'):
            self.ui.label_location.setText("")
        path_row = getattr(self.ui, "output_path_row", None)
        if path_row is not None:
            path_row.hide()
            
        # Keep Start enabled when the queue still has work, even with no preview clip.
        if hasattr(self.ui, 'btn_start'):
            if hasattr(self, "_sync_start_render_enabled"):
                self._sync_start_render_enabled()
            else:
                self.ui.btn_start.setEnabled(False)

        self._reset_player_placeholder_default()

    def _ignore_playback_stall(self, seconds=0.5):
        """Suppress stall / stale-EOF handling briefly after seeks or clip switches.

        Playhead updates keep running — only EOF latch and stall overlay grace
        use this window (freezing the whole UI timer used to park the scrubber
        at 0 then teleport when grace ended).
        """
        until = time.time() + seconds
        self._playback_ignore_stall_until = until
        self._ignore_vlc_until = until
        self._playback_last_time_pos = None
        self._playback_stall_since = None
        self._playback_recover_at = None

    def _get_buffering_overlay(self):
        overlay = getattr(self, '_buffering_overlay', None)
        if overlay is None:
            from steempeg.ui.player.buffering_overlay import BufferingOverlay
            # Unowned Tool on Windows — parenting to the shell made every Buffering
            # flicker re-stack Steempeg over Explorer / browser tabs.
            overlay = BufferingOverlay(parent=None)
            self._buffering_overlay = overlay
        return overlay

    def _set_playback_loading(self, active, message="Buffering…"):
        # Windows: never mount the floating Buffering Tool while MPV is alive.
        # Owned/transient Tools (and even “unowned” ones Qt re-parents) re-stack
        # the Steempeg shell over Explorer / Zen whenever the pill flickers on
        # stall — only with a clip open. v46 used a child overlay (no Z steal).
        if sys.platform == "win32":
            overlay = getattr(self, '_buffering_overlay', None)
            if overlay is not None:
                try:
                    overlay.hide_loading()
                except RuntimeError:
                    pass
            self._playback_loading_active = False
            self._playback_recover_at = None
            return
        # Render the indicator in a SEPARATE top-level tool window, never as a Qt
        # child over the native mpv surface — that overlap was the root cause of the
        # splitter stutter. A floating window composites independently and is safe.
        app = QApplication.instance()
        if active and (
            (app is not None and app.applicationState() != Qt.ApplicationState.ApplicationActive)
            or self._main_shell_is_minimized()
            or getattr(self, "_portable_clip_picker_open", False)
            or getattr(self, "_portable_render_settings_open", False)
        ):
            overlay = getattr(self, '_buffering_overlay', None)
            if overlay is not None:
                overlay.hide_loading()
            self._playback_loading_active = False
            self._playback_recover_at = None
            return
        if active:
            self._playback_loading_active = True
            self._playback_recover_at = None
            overlay = self._get_buffering_overlay()
            anchor = getattr(self, 'mpv_wrapper', None) or getattr(self.ui, 'video_container', None)
            overlay.show_loading(anchor, message)
        else:
            overlay = getattr(self, '_buffering_overlay', None)
            if overlay is not None and getattr(self, '_playback_loading_active', False):
                overlay.hide_loading()
            self._playback_loading_active = False
            self._playback_recover_at = None
            self._playback_stall_since = None

    def _mpv_is_buffering(self):
        """True only while mpv has paused to wait for cache.

        Do not use cache-buffering-state: on local files it often stays at 100
        (fully filled) during healthy playback, which would pin the overlay on.
        """
        if not hasattr(self, 'player') or not self.player:
            return False
        try:
            return bool(getattr(self.player, 'paused_for_cache', False))
        except Exception:
            return False

    def _playback_frame_interval_sec(self):
        """Nominal video frame duration from mpv, or None if unknown."""
        if not hasattr(self, 'player') or not self.player:
            return None
        fps = None
        for attr in ('estimated_vf_fps', 'container_fps'):
            try:
                val = getattr(self.player, attr, None)
                if val is not None and float(val) > 0:
                    fps = float(val)
                    break
            except Exception:
                continue
        if not fps:
            return None
        return 1.0 / fps

    def _playback_stall_threshold_sec(self):
        """How long time_pos may stay flat before we treat it as buffering.

        Low-FPS files advance time_pos only on frame boundaries (1s steps at
        1 FPS). A fixed 0.35s threshold false-triggers between every frame and
        the 0.2s continuous-recovery debounce can never clear it.
        """
        base = 0.35
        frame_interval = self._playback_frame_interval_sec()
        if frame_interval is None:
            return base
        # One frame + timer/jitter margin; never tighter than the DASH default.
        return max(base, frame_interval + 0.25)

    def _update_playback_loading_state(self):
        """Show a loading overlay when MPV is buffering or playback time stalls."""
        if not hasattr(self, 'player') or not self.player:
            return

        app = QApplication.instance()
        if app is not None and app.applicationState() != Qt.ApplicationState.ApplicationActive:
            if getattr(self, '_playback_loading_active', False):
                self._set_playback_loading(False)
            return

        if getattr(self, '_is_switching', False):
            return

        # Quality-gear remux hold owns the overlay until seek restore lands.
        if getattr(self, '_remux_quality_hold_active', False):
            msg = getattr(self, "_remux_quality_hold_message", None) or "Buffering…"
            self._set_playback_loading(True, msg)
            return

        # Growing remux still encoding after seek restore: mpv often sits in
        # paused_for_cache / flat time_pos. Stall logic would pin "Buffering…"
        # forever — _tick keeps Showing Preparing % instead.
        remux_pair = getattr(self, "_progressive_remux", None)
        if remux_pair is not None:
            try:
                _gen, job = remux_pair
                if job is not None and job.poll() is None:
                    return
            except Exception:
                pass

        now = time.time()
        if now < getattr(self, '_playback_ignore_stall_until', 0):
            return

        timeline = getattr(self, 'custom_timeline', None)
        if timeline is None or not timeline.isEnabled():
            self._set_playback_loading(False)
            return

        if (
            getattr(self.player, 'pause', True)
            or getattr(self, '_force_pause', False)
            or getattr(self.player, 'eof_reached', False)
        ):
            self._set_playback_loading(False)
            self._playback_last_time_pos = None
            return

        try:
            if self._mpv_is_buffering():
                self._set_playback_loading(True, "Buffering…")
                self._playback_last_time_pos = self.player.time_pos
                return

            time_sec = self.player.time_pos
            if time_sec is None:
                self._set_playback_loading(True, "Buffering…")
                return

            duration_sec = self._playback_duration_sec()
            if not duration_sec:
                duration_sec = getattr(self, 'current_clip_duration_sec', None) or self.player.duration
            if duration_sec and time_sec >= duration_sec - 0.05:
                self._set_playback_loading(False)
                return

            last_pos = getattr(self, '_playback_last_time_pos', None)
            if last_pos is None or abs(time_sec - last_pos) > 0.02:
                jump = 0.0 if last_pos is None else abs(time_sec - last_pos)
                self._playback_last_time_pos = time_sec
                self._playback_stall_since = None
                if getattr(self, '_playback_loading_active', False):
                    # Low-FPS clocks jump once per frame then sit flat. Clear on a
                    # real frame step; keep the short debounce only for tiny drifts.
                    if jump >= 0.15:
                        self._set_playback_loading(False)
                    elif self._playback_recover_at is None:
                        self._playback_recover_at = now
                    elif now - self._playback_recover_at >= 0.2:
                        self._set_playback_loading(False)
                return

            stall_limit = self._playback_stall_threshold_sec()
            if self._playback_stall_since is None:
                self._playback_stall_since = now
            elif now - self._playback_stall_since >= stall_limit:
                self._set_playback_loading(True, "Buffering…")
        except Exception:
            pass

    def _clear_preview_switch_gates(self) -> None:
        """Drop spam-click / first-frame gates (never leave these stuck)."""
        self._is_switching = False
        self._awaiting_first_frame = False

    def _arm_preview_switch_watchdog(self, switch_gen: int) -> None:
        """Hard timeout so a missed first-frame reveal cannot ignore clicks forever.

        Linux remux/DASH opens are where guards have stuck in the wild; Windows
        gets a shorter shared watchdog that is still past the soft 800ms finish.
        """
        delay_ms = 2500 if sys.platform != "win32" else 1500
        QTimer.singleShot(
            delay_ms, lambda g=switch_gen: self._preview_switch_watchdog_fire(g)
        )

    def _preview_switch_watchdog_fire(self, switch_gen: int) -> None:
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        if self._first_frame_probe_pending(switch_gen):
            QTimer.singleShot(250, lambda g=switch_gen: self._preview_switch_watchdog_fire(g))
            return
        stuck_switch = bool(getattr(self, "_is_switching", False))
        stuck_await = bool(getattr(self, "_awaiting_first_frame", False))
        if not stuck_switch and not stuck_await:
            return
        mpv_alive = False
        try:
            mpv_alive = bool(self._mpv_has_media())
        except Exception:
            mpv_alive = False
        logging.warning(
            "Preview switch watchdog: clearing stuck gates "
            "(switching=%s awaiting=%s mpv_media=%s gen=%s)",
            stuck_switch,
            stuck_await,
            mpv_alive,
            switch_gen,
        )
        # Prefer the normal reveal path when mpv already has media so timeline
        # thumbs / deferred chrome still run.
        if stuck_await:
            self._first_frame_deadline = 0
            self._reveal_video_when_ready()
        if getattr(self, "_is_switching", False) or getattr(
            self, "_awaiting_first_frame", False
        ):
            if hasattr(self, "video_stack") and hasattr(self.ui, "video_container"):
                try:
                    self.video_stack.setCurrentWidget(self.ui.video_container)
                except Exception:
                    pass
            self._kick_linux_embed_surface()
            self._finish_preview_switch(switch_gen)
            clip = getattr(self, "_preview_clip_path", None)
            if clip and hasattr(self, "_maybe_start_thumbs_after_quality"):
                self._maybe_start_thumbs_after_quality(clip)

    def _first_frame_probe_pending(self, gen) -> bool:
        result = getattr(self, "_first_frame_probe_result", None)
        return bool(result and result[0] == gen and not result[3]
                    and getattr(self, "_first_frame_probe_player", None) is getattr(self, "player", None))

    def _start_first_frame_probe(self, gen: int) -> None:
        """Read potentially blocking MPV properties away from the GUI thread."""
        player = getattr(self, "player", None)
        self._first_frame_probe_player = player
        self._first_frame_probe_result = (gen, False, False, False)

        def current():
            return gen == getattr(self, "_media_switch_gen", 0) and player is getattr(self, "player", None)

        def probe():
            deadline = time.monotonic() + 0.65
            ready = alive = False
            try:
                while current():
                    width = player.width if player is not None else None
                    if not current():
                        return
                    pos = player.time_pos if player is not None else None
                    alive = pos is not None and float(pos) >= 0
                    ready = bool(width) and alive
                    if ready or time.monotonic() >= deadline:
                        break
                    time.sleep(0.008)
            except Exception:
                logging.debug("First-frame readiness query failed", exc_info=True)
            if current():
                self._first_frame_probe_result = (gen, ready, alive, True)
                ui_obj = getattr(self, "ui", None)
                if ui_obj is not None:
                    QTimer.singleShot(0, ui_obj, self._reveal_video_when_ready)

        threading.Thread(target=probe, name="mpv-first-frame", daemon=True).start()

    def _reveal_video_when_ready(self):
        """Swap the placeholder for the live mpv surface once the first frame exists.

        The worker publishes readiness; this GUI callback never queries a busy
        decoder. A newer selection invalidates its result without waiting.
        """
        if not getattr(self, '_awaiting_first_frame', False):
            return
        switch_gen = getattr(self, "_preview_switch_gen", None)
        if switch_gen is not None and switch_gen != getattr(self, "_media_switch_gen", 0):
            return

        result = getattr(self, "_first_frame_probe_result", None)
        if result is None or result[0] != switch_gen:
            self._start_first_frame_probe(switch_gen)
            result = self._first_frame_probe_result
        _, ready, playback_alive, done = result

        if ready or playback_alive:
            self._complete_clip_open_loading()

        if not ready and (not done or time.time() < getattr(self, '_first_frame_deadline', 0)):
            if (
                hasattr(self, "update_clip_open_loading_progress")
                and getattr(self, "_clip_open_loading_hosts", None)
            ):
                t0 = getattr(self, "_clip_open_play_t0", None)
                if t0:
                    elapsed = max(0.0, time.time() - float(t0))
                    pct = min(92, 70 + int(elapsed * 40))
                else:
                    pct = 70
                self.update_clip_open_loading_progress(pct)
            QTimer.singleShot(16, self._reveal_video_when_ready)
            return

        # Deadline hit with audio-only so far — still show the surface rather
        # than leave a blank page under a playing soundtrack.
        if not ready and playback_alive:
            ready = True
        if not ready and time.time() >= getattr(self, '_first_frame_deadline', 0):
            ready = True

        self._awaiting_first_frame = False
        if sys.platform == "win32":
            try:
                from steempeg.infra.window_focus import mark_embed_noactivate

                mark_embed_noactivate(getattr(self, "mpv_screen", None))
            except Exception:
                pass
        else:
            # Pay CUDA lavfi graph init once while the open overlay still covers
            # the player — later quality-gear switches stay live without a stall.
            try:
                from steempeg.ui.player import preview_quality as pq

                warmed = pq.warm_linux_preview_scale(getattr(self, "player", None))
                # Warm strips vf — put the user's gear preset back.
                if warmed and hasattr(self, "_apply_saved_preview_quality_to_player"):
                    self._apply_saved_preview_quality_to_player()
            except Exception:
                logging.debug("Linux preview vf warm failed", exc_info=True)
        if hasattr(self, 'video_stack') and hasattr(self.ui, 'video_container'):
            self.video_stack.setCurrentWidget(self.ui.video_container)
        self._kick_linux_embed_surface()
        if sys.platform != "win32":
            QTimer.singleShot(0, self._kick_linux_embed_surface)
            # VO reconfiguration can finish after Qt reveals the parent. A
            # bounded retry covers that ordering without polling during playback.
            def settle_embed(gen=switch_gen):
                if gen == getattr(self, "_media_switch_gen", 0):
                    self._kick_linux_embed_surface()

            QTimer.singleShot(100, settle_embed)
            QTimer.singleShot(300, settle_embed)
        # Switching gate can clear as soon as the new picture is visible.
        self._finish_preview_switch(switch_gen)
        clip = getattr(self, "_preview_clip_path", None)
        if clip and hasattr(self, "_maybe_start_thumbs_after_quality"):
            self._maybe_start_thumbs_after_quality(clip)
        if hasattr(self, "_record_salvage_playback_evidence"):
            self._record_salvage_playback_evidence()
        if hasattr(self, "_schedule_salvage_verification"):
            self._schedule_salvage_verification()

    def _sync_play_button_icon(self, *, paused: bool | None = None) -> None:
        """Keep the centre play/pause glyph aligned with mpv pause state."""
        if not hasattr(self.ui, "btn_play"):
            return
        if paused is None:
            try:
                paused = bool(getattr(self.player, "pause", True)) or bool(
                    getattr(self.player, "eof_reached", False)
                )
            except Exception:
                paused = True
        icon = playback_transport_icon("icon_play.png" if paused else "icon_pause.png")
        button = self.ui.btn_play
        if button.icon().cacheKey() != icon.cacheKey():
            button.setIcon(icon)

    def toggle_play(self, *args, pulse: bool = False):
        """ Toggles Play/Pause state in MPV and updates the button icon.

        ``*args`` absorbs QPushButton.clicked(bool) so the checked flag is not
        mistaken for ``pulse``.
        """
        del args
        if not hasattr(self, 'custom_timeline') or not self.custom_timeline.isEnabled():
            logging.debug("[video-click] toggle ignored: timeline disabled")
            return
        if not getattr(self, 'player', None):
            logging.debug("[video-click] toggle ignored: no player")
            return
        try:
            path = self.player.path
            if path is None:
                return
        except Exception:
            # Dead libmpv core — drop handle; next clip click recreates it.
            self._discard_dead_linux_mpv()
            return

        try:
            # At EOF mpv may keep time_pos at the last frame or return None.
            at_end = bool(getattr(self.player, "eof_reached", False)) and not getattr(
                self, "_restart_from_eof", False
            )
            was_paused = bool(self.player.pause)
            if was_paused or at_end:
                canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
                multi_restarted = False
                use_multi_preview = (
                    canvas is not None
                    and canvas.trim_controller.has_multi_step_sequence
                    and canvas.repeat_bounds is None
                )
                if use_multi_preview:
                    preview = self._get_trim_preview_controller()
                    if not canvas.repeat_enabled:
                        preview.reset()
                    else:
                        ordered = canvas.trim_controller.ordered_segments
                        if ordered and (
                            preview.is_finished
                            or (at_end and not preview.in_manual_gap_mode)
                        ):
                            start_ms = float(ordered[0].start_ms)
                            start_sec = start_ms / 1000.0
                            restarted_dash = False
                            if (
                                at_end
                                and str(path).lower().rsplit(",", 2)[0].endswith(".mpd")
                                and not getattr(self, "_is_switching", False)
                                and not getattr(self, "_awaiting_first_frame", False)
                            ):
                                logging.debug("Restarting DASH Multi-Trim preview after EOF")
                                self.player.play(path)
                                restarted_dash = True
                                if sys.platform.startswith("linux"):
                                    self._kick_linux_embed_surface()
                                if start_sec > 0.05:
                                    self._safe_mpv_seek(start_sec)
                            elif not self._safe_mpv_seek(start_sec):
                                return
                            if at_end:
                                self._restart_from_eof = True
                                self._restart_from_eof_target_ms = float(start_ms)
                            self._ignore_playback_stall(0.75 if restarted_dash else 0.5)
                            preview.notify_restart_preview(start_ms, 0)
                            self.custom_timeline.force_jump(start_ms, seek=False)
                            canvas.is_playing = True
                            canvas.vlc_last_update_time = time.perf_counter()
                            canvas.user_seek_lock_time = 0.0
                            multi_restarted = True

                if at_end and not multi_restarted:
                    restarted_dash = False
                    if (
                        str(path).lower().rsplit(",", 2)[0].endswith(".mpd")
                        and not getattr(self, "_is_switching", False)
                        and not getattr(self, "_awaiting_first_frame", False)
                    ):
                        # The DASH demuxer can return EOF again after a seek.
                        logging.debug("Restarting DASH preview after EOF")
                        self.player.play(path)
                        restarted_dash = True
                        if sys.platform.startswith("linux"):
                            self._kick_linux_embed_surface()
                    elif not self._safe_mpv_seek(0):
                        return
                    self._restart_from_eof = True
                    self._restart_from_eof_target_ms = 0.0
                    self._ignore_playback_stall(0.75 if restarted_dash else 0.5)
                    self.custom_timeline.force_jump(0, seek=False)
                    if canvas is not None:
                        canvas.is_playing = True
                        canvas.vlc_last_update_time = time.perf_counter()
                        canvas.user_seek_lock_time = 0.0
                paused = False
            else:
                self._restart_from_eof = False
                paused = True
            self.player.pause = paused
            logging.debug("[video-click] transport applied: paused=%s pulse=%s", paused, pulse)
            self._sync_play_button_icon(paused=paused)
            if pulse:
                self._pulse_play_pause_on_surface(paused=paused)
        except Exception as exc:
            logging.warning("toggle_play ignored (mpv dead?): %s", exc)
            self._discard_dead_linux_mpv()

    def _pulse_play_pause_on_surface(self, *, paused: bool) -> None:
        """Brief YouTube-style circle with play/pause glyph over the video."""
        overlay = getattr(self, "_play_pause_pulse", None)
        if overlay is None:
            from steempeg.ui.player.mpv_osd import MpvPlayPausePulse

            overlay = MpvPlayPausePulse(lambda: getattr(self, "player", None), self.mpv_screen)
            self._play_pause_pulse = overlay
        anchor = getattr(self, "mpv_wrapper", None) or getattr(
            getattr(self, "ui", None), "video_container", None
        )
        try:
            overlay.pulse(anchor, paused=paused)
        except Exception:
            logging.debug("play/pause pulse failed", exc_info=True)
            return

    def _on_video_surface_click(self) -> None:
        """LMB on the picture → same as footer Play/Pause, with pulse feedback.

        Rapid clicks are allowed: each one toggles playback and **interrupts** the
        pulse so the new play/pause glyph restarts immediately. Pointer handlers
        pair press/release events; no time-based gate discards subsequent clicks.
        Skip when a zoom-pan drag just finished (drag ≠ click).
        """
        if getattr(self, "_is_closing", False):
            return
        if getattr(self, "_preview_zoom_suppress_click", False):
            self._preview_zoom_suppress_click = False
            logging.debug("[video-click] ignored: completed pan gesture")
            return
        # Don't steal clicks while a modal / popup is up.
        try:
            if QApplication.activeModalWidget() is not None:
                logging.debug("[video-click] ignored: active modal")
                return
            if QApplication.activePopupWidget() is not None:
                logging.debug("[video-click] ignored: active popup")
                return
        except Exception:
            pass
        if getattr(self, "is_fullscreen", False) and hasattr(
            self, "wake_up_fullscreen_controls"
        ):
            self.wake_up_fullscreen_controls()
        self.toggle_play(pulse=True)

    def set_vlc_volume(self, value):
        """Pass volume to MPV with a perceptual curve (slider may exceed 100% when boost is on)."""
        if hasattr(self, 'player') and self.player:
            if value > 0:
                # Unity at 100%; >100% soft-amps (e.g. 200% → ~141, 500% → ~224 mpv).
                perceived_volume = (value / 100.0) ** 0.5 * 100.0
            else:
                perceived_volume = 0.0

            # mpv clamps above volume-max (default ~130); raise for boost ceilings.
            try:
                from steempeg.ui.player_boost import get_volume_boost_ceiling

                ceil_pct = max(int(value) if value else 0, get_volume_boost_ceiling(), 100)
                needed_max = (ceil_pct / 100.0) ** 0.5 * 100.0
                cur_max = float(self.player["volume-max"] or 100.0)
                if cur_max + 0.5 < needed_max:
                    self.player["volume-max"] = needed_max
            except Exception:
                pass

            self.player.volume = perceived_volume

    def _sync_mpv_pitch_filter(self, speed_float: float) -> None:
        """Attach rubberband only off 1.0x; at 1.0x it adds ~160ms latency and EOF drain stall."""
        player = getattr(self, "player", None)
        if not player:
            return
        want_rb = abs(float(speed_float) - 1.0) > 1e-3
        tracked_player = getattr(self, "_mpv_rubberband_player", None)
        if tracked_player is not player:
            self._mpv_rubberband_player = player
            self._mpv_rubberband_active = False
        if bool(getattr(self, "_mpv_rubberband_active", False)) == want_rb:
            return
        try:
            player["af"] = "rubberband" if want_rb else ""
            self._mpv_rubberband_active = want_rb
        except Exception as exc:
            logging.warning("mpv rubberband af update failed: %s", exc)

    def set_vlc_speed(self, value):
        """ Passes the speed value to MPV (MPV handles pitch correction automatically) """
        if hasattr(self, 'player') and self.player:
            # Slider units are tenths (10 = 1.0x); ceiling may be 50 / 80 / 100.
            speed_float = value / 10.0
            self.player.speed = speed_float
            self._sync_mpv_pitch_filter(speed_float)
            # Keep the timeline's playhead interpolation in sync with the real rate,
            # otherwise the playhead jitters at non-1x speeds (e.g. 0.1x when zoomed in).
            if hasattr(self, 'custom_timeline') and hasattr(self.custom_timeline, 'canvas'):
                self.custom_timeline.canvas.playback_speed = speed_float
