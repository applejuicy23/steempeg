"""Steempeg shell startup layout, splitter rules, side gutters, queue hover, and density scaling."""
from __future__ import annotations

import os
from steempeg.ui import design_tokens as tok
from steempeg.ui.ui_theme import set_stylesheet_if_changed as _theme_style
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup, compact_combo_stylesheet
import logging
from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtWidgets import QApplication
from PySide6.QtGui import QIcon
from steempeg.ui.widgets import AnimatedRenderBar
from steempeg.ui.shell_helpers import get_resource_path


class ShellLayoutDensityMixin:
    """Mixin slice extracted from ``steempeg.app.SteempegApp``."""

    def _sync_startup_layout(self):
        """Density / library restore / startup scans — call while shell is still hidden.

        Must run before the first ShowWindow. Doing this after showMaximized paints
        a black HWND and Windows stamps «Not Responding» while the UI thread works.
        """
        def _spin():
            # Prefer no-sleep pump during sync so spinner keeps moving without
            # stretching the blocking restore with artificial frame delays.
            try:
                from steempeg.ui.launch_splash import launch_splash_pump

                launch_splash_pump()
                return
            except Exception:
                pass
            fn = getattr(self, "_launch_splash_keepalive", None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:
                    pass
            # Splash already gone — still pump so Progressive batch signals / timers
            # cannot starve the event loop into a fake freeze.
            try:
                from PySide6.QtCore import QEventLoop
                from PySide6.QtWidgets import QApplication

                QApplication.processEvents(
                    QEventLoop.ProcessEventsFlag.ExcludeUserInputEvents, 16
                )
            except Exception:
                pass

        self._ui_density = None  # force chrome density for the real window size
        self._apply_startup_splitter_sizes()
        _spin()
        self._refresh_player_footer_chrome()
        if hasattr(self, "apply_desktop_render_layout"):
            self.apply_desktop_render_layout()
        if hasattr(self, "_sync_library_mode_chrome"):
            self._sync_library_mode_chrome()
        _spin()
        if hasattr(self, "_restore_library_ui_state"):
            self._restore_library_ui_state()
            # Second restore runs under the startup settle veil (post-maximize),
            # not as a naked 500ms flash of tab/footer chrome after show.
            if not getattr(self, "_startup_settle_active", False):
                QTimer.singleShot(500, self._restore_library_ui_state)
        if hasattr(self, "_library_ui_persist_ready"):
            QTimer.singleShot(250, lambda: setattr(self, "_library_ui_persist_ready", True))
        _spin()
        self.refresh_render_queue_panel(sync_splitter=True)
        self._ensure_startup_queue_open()
        _spin()
        self._start_startup_scans_after_restore()
        _spin()

    def _persist_queue_panel_open(self, open_: bool) -> None:
        """Remember Render Queue open/closed (always, even when full layout recall is off)."""
        if hasattr(self, "save_layout_setting"):
            self.save_layout_setting("queue_panel_open", bool(open_))

    def _restore_queue_panel_collapsed_from_settings(self) -> None:
        """Seed ``_queue_user_collapsed`` from last session before splitter sync."""
        jobs = getattr(self, "render_queue", None)
        if jobs is None or len(jobs) == 0:
            self._queue_user_collapsed = False
            self._queue_sync_had_jobs = False
            return
        # Jobs already exist from disk — not a fresh enqueue this session.
        self._queue_sync_had_jobs = True
        saved = None
        if hasattr(self, "get_layout_setting"):
            saved = self.get_layout_setting("queue_panel_open", None)
        if saved is None:
            # Legacy installs: open when jobs exist (previous always-open behavior).
            self._queue_user_collapsed = False
            return
        self._queue_user_collapsed = not bool(saved)

    def _queue_panel_should_open_on_startup(self) -> bool:
        """True when last session left Render Queue open (or legacy: jobs exist)."""
        jobs = getattr(self, "render_queue", None)
        if jobs is None or len(jobs) == 0:
            return False
        saved = None
        if hasattr(self, "get_layout_setting"):
            saved = self.get_layout_setting("queue_panel_open", None)
        if saved is None:
            return True
        return bool(saved)

    def _ensure_startup_queue_open(self) -> None:
        """Restore Render Queue open/closed after geometry settles.

        Early open against a fake splitter total stretches to ~half the column
        once the window maximizes; always re-apply the saved pixel width here
        when the pane should be open.
        """
        if getattr(self, "_portable_shell", False):
            return
        if getattr(self, "is_theater", False) or getattr(self, "is_fullscreen", False):
            return
        if self._queue_hover_is_floating():
            return
        jobs = getattr(self, "render_queue", None)
        if jobs is None or len(jobs) == 0:
            return
        # Mark had-jobs so a later refresh does not treat this as a fresh enqueue.
        self._queue_sync_had_jobs = True
        if not self._queue_panel_should_open_on_startup():
            self._queue_user_collapsed = True
            if hasattr(self, "_close_queue_pane"):
                self._close_queue_pane()
            elif hasattr(self, "sync_queue_minimum"):
                rhs = getattr(self, "right_h_splitter", None)
                if rhs is not None:
                    total = sum(rhs.sizes()) or int(rhs.width() or 0) or 1
                    rhs.setSizes([max(int(total), 1), 0])
            if hasattr(self, "sync_queue_minimum"):
                self.sync_queue_minimum()
            return
        self._queue_user_collapsed = False
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None:
            panel.show()
        if hasattr(self, "_open_queue_in_right_splitter"):
            self._open_queue_in_right_splitter()

    def _start_startup_scans_after_restore(self) -> None:
        """Kick off initial library scans once the shell is stable."""
        if not getattr(self, "_start_startup_scans_pending", False):
            return
        self._start_startup_scans_pending = False

        settings = {}
        if hasattr(self, "load_user_settings"):
            try:
                settings = self.load_user_settings() or {}
            except Exception:
                settings = {}
        from steempeg.ui.settings_prefs import (
            SCAN_CACHE,
            SCAN_FULL,
            SCAN_PROGRESSIVE,
            SCAN_SMART,
            load_startup_library_scan,
        )

        mode = load_startup_library_scan(settings)
        # First-launch Steam folder discover overrides Progressive for this boot only.
        if getattr(self, "_force_full_startup_scan", False) and mode == SCAN_PROGRESSIVE:
            logging.info(
                "Startup library scan: Full (first-launch Steam folders; "
                "Progressive resumes next launch)"
            )
            mode = SCAN_FULL
            self._force_full_startup_scan = False

        self._startup_scan_mode = mode
        from steempeg.ui.workspace_session import WorkspaceSession

        self._workspace_session = WorkspaceSession(self, settings)

        def _restore_session_side_libraries(*, restored_clips: bool) -> None:
            """Paint Rendered + Screenshots from session JSON (Skip / Smart)."""
            def _spin_lib():
                try:
                    from steempeg.ui.launch_splash import launch_splash_pump

                    launch_splash_pump()
                    return
                except Exception:
                    pass
                fn = getattr(self, "_launch_splash_keepalive", None)
                if callable(fn):
                    try:
                        fn()
                    except Exception:
                        pass

            _spin_lib()
            restored_rendered = False
            if hasattr(self, "restore_rendered_from_session_cache"):
                restored_rendered = bool(self.restore_rendered_from_session_cache())
            _spin_lib()
            restored_shots = False
            # Screenshots: JSON off-UI. Scroll mode waits for the tab; full mode
            # quietly drips placeholders after show (v50). Thumbs stay viewport-lazy.
            if hasattr(self, "_begin_screenshots_session_restore_async"):
                self._begin_screenshots_session_restore_async()
                restored_shots = True
            # Clips restore clears startup + Ready itself when it succeeds.
            if not restored_clips:
                self._startup_library_scan_active = False
                if hasattr(self, "update_status_indicator"):
                    if restored_rendered or restored_shots:
                        self.update_status_indicator("Ready", "ready")
                    elif getattr(self, "clips_folders", None):
                        self.update_status_indicator(
                            "Ready — no library snapshot", "ready"
                        )
                    else:
                        self.update_status_indicator(
                            "Ready — no library folders", "ready"
                        )

        def _start_cache_style(*, append_new: bool, require_exists: bool, label: str) -> bool:
            logging.info("Startup library scan: %s", label)
            self._defer_rendered_scan_until_clips_done = False
            restored_clips = False
            if getattr(self, "clips_folders", None):
                self._startup_library_scan_active = True
                if hasattr(self, "restore_clips_from_session_cache"):
                    restored_clips = bool(
                        self.restore_clips_from_session_cache(
                            append_new=append_new,
                            require_exists=require_exists,
                        )
                    )
            _restore_session_side_libraries(restored_clips=restored_clips)
            return restored_clips

        def _start():
            # Clips first; Rendered is deferred until clips finishes (Quick/Full).
            if mode == SCAN_PROGRESSIVE:
                logging.info("Startup library scan: Progressive")
                restored_clips = False
                if getattr(self, "clips_folders", None):
                    self._startup_library_scan_active = True
                    self._defer_rendered_scan_until_clips_done = False
                    if hasattr(self, "start_progressive_clips_library"):
                        restored_clips = bool(self.start_progressive_clips_library())
                    if not restored_clips:
                        self._startup_library_scan_active = False
                # v50: eager Rendered (+ screenshots catalog) while shell still hidden.
                _restore_session_side_libraries(restored_clips=restored_clips)
                return

            if mode == SCAN_CACHE:
                _start_cache_style(
                    append_new=True,
                    require_exists=False,
                    label="Skip (session snapshot)",
                )
                return

            if mode == SCAN_SMART:
                from steempeg.library.clips_library_cache import (
                    library_fingerprint_unchanged,
                )

                roots = list(getattr(self, "clips_folders", None) or [])
                unchanged = False
                if roots:
                    try:
                        unchanged = library_fingerprint_unchanged(
                            getattr(self, "cache_dir", None),
                            roots,
                        )
                    except Exception:
                        logging.debug(
                            "Smart Launch fingerprint check failed",
                            exc_info=True,
                        )
                        unchanged = False

                if unchanged:
                    _start_cache_style(
                        append_new=False,
                        require_exists=False,
                        label="Smart Launch (unchanged — session snapshot)",
                    )
                    return

                # Fingerprint missing/corrupt or roots changed: paint cache first,
                # drop gone folders, then quietly append only new clip paths.
                restored = False
                if roots and hasattr(self, "restore_clips_from_session_cache"):
                    restored = _start_cache_style(
                        append_new=True,
                        require_exists=True,
                        label="Smart Launch (changed — snapshot + incremental)",
                    )
                if restored:
                    return

                logging.info(
                    "Startup library scan: Smart Launch (no snapshot — Quick)"
                )
                if roots:
                    self._startup_library_scan_active = True
                    self._defer_rendered_scan_until_clips_done = True
                    self.scan_clips(fast=True, lazy_cards=False)
                elif hasattr(self, "scan_rendered_outputs"):
                    self.scan_rendered_outputs()
                if hasattr(self, "_begin_screenshots_session_restore_async"):
                    self._begin_screenshots_session_restore_async()
                return

            # Full: after folders + ffprobe, also refresh Steam icons/names
            # (same as Refresh ▾) once the list is painted — see library controller.
            self._startup_refresh_steam_meta = mode == SCAN_FULL
            if getattr(self, "clips_folders", None):
                self._startup_library_scan_active = True
                self._defer_rendered_scan_until_clips_done = True
                if mode == SCAN_FULL:
                    logging.info(
                        "Startup library scan: Full "
                        "(folders + ffprobe + Steam icons/names)"
                    )
                else:
                    logging.info(
                        "Startup library scan: Quick (folders + cached health)"
                    )
                # Full/Quick finish only after all cards are built. Progressive
                # owns viewport-only loading through its separate startup path.
                self.scan_clips(fast=(mode != SCAN_FULL), lazy_cards=False)
            elif hasattr(self, "scan_rendered_outputs"):
                self._startup_refresh_steam_meta = False
                self.scan_rendered_outputs()
            # Screenshots: catalog warm only — shelf paints on tab open / scroll.
            if hasattr(self, "_begin_screenshots_session_restore_async"):
                self._begin_screenshots_session_restore_async()

        # Skip / Smart / Progressive: paint synchronously while still hidden.
        # Quick/Full: defer one tick so maximize geometry can settle first.
        if mode in (SCAN_CACHE, SCAN_SMART, SCAN_PROGRESSIVE):
            _start()
        else:
            QTimer.singleShot(0, _start)

    def on_main_window_resized(self):
        """Keep panel minimums + chrome density in sync with window width."""
        native_scale = getattr(QApplication.instance(), "native_interface_scale", None)
        if native_scale is not None and native_scale.is_applying:
            return
        # Mins must track live; density restyle is deferred so continuous
        # lerp doesn't thrash queue cards / DWM on every pixel.
        self._apply_responsive_layout_mins(apply_density=False)
        timer = getattr(self, "_density_resize_timer", None)
        # While the startup veil / dash-glue grace is up, keep density flushing
        # immediately so the post-maximize restyle cannot re-sink the dash.
        if not getattr(self, "_startup_settle_active", False) and not getattr(
            self, "_startup_dash_glue_grace", False
        ):
            self._density_resize_defer_ms = 120
            defer_ms = 120
        else:
            defer_ms = int(getattr(self, "_density_resize_defer_ms", 0) or 0)
        if timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self.ui if hasattr(self, "ui") else None)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_ui_density_after_resize)
            self._density_resize_timer = timer
        timer.setInterval(max(0, defer_ms))
        timer.start()

    def _flush_ui_density_after_resize(self):
        self._apply_responsive_layout_mins(apply_density=True)

    def _apply_native_scale_layout(self, scale):
        """Settle density and the render strip before Qt Live resumes painting."""
        timer = getattr(self, "_density_resize_timer", None)
        if timer is not None:
            timer.stop()
        self._flush_ui_density_after_resize()
        self._settle_portable_like_dash()
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps(scale=scale)
        self._schedule_live_interface_scale_save(scale)

    def _schedule_live_interface_scale_save(self, scale) -> None:
        """Persist Qt Live scale changes without hitting disk mid-resize."""
        if getattr(self, "_suppress_live_scale_save", False):
            return
        from steempeg.ui.settings_prefs import normalize_interface_scale

        percent = normalize_interface_scale(int(getattr(scale, "percent", 0) or 0))
        if not percent:
            return
        self._pending_live_interface_scale_save = percent
        timer = getattr(self, "_live_scale_save_timer", None)
        if timer is None:
            parent = getattr(self, "ui", None)
            timer = QTimer(parent if parent is not None else self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._flush_live_interface_scale_save)
            self._live_scale_save_timer = timer
        timer.start(150)

    def _flush_live_interface_scale_save(self) -> None:
        """Write any pending Qt Live scale change to ``settings.json``."""
        timer = getattr(self, "_live_scale_save_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        pending = getattr(self, "_pending_live_interface_scale_save", None)
        self._pending_live_interface_scale_save = None
        if pending is None:
            return
        from steempeg.ui.settings_prefs import KEY_INTERFACE_SCALE, normalize_interface_scale

        percent = normalize_interface_scale(pending)
        if not percent:
            return
        current = 0
        if hasattr(self, "load_user_settings"):
            try:
                current = normalize_interface_scale(
                    (self.load_user_settings() or {}).get(KEY_INTERFACE_SCALE)
                )
            except Exception:
                current = 0
        if current != percent and hasattr(self, "save_user_settings"):
            if self.save_user_settings(KEY_INTERFACE_SCALE, percent):
                logging.info("Saved Qt Live interface scale: %d%%", percent)
                warmup = getattr(self, "_settings_warmup", None)
                snap = getattr(warmup, "snapshot", None)
                if snap is not None and hasattr(snap, "sync_live_keys"):
                    snap.sync_live_keys({KEY_INTERFACE_SCALE: percent})

    def _apply_responsive_layout_mins(self, *, apply_density: bool = True):
        """Lerp panel mins + chrome density with window width + physical PPI."""
        from steempeg.ui.layout_defaults import left_panel_min_width
        from steempeg.ui.ui_density import chrome_equal, density_for_width

        # Mid-drag Stage B owns mins/sizes — clamp here fights kiss (esp. Queue-left).
        if getattr(self, "_splitter_dragging", False):
            return

        w = int(self.ui.width() or 0)
        if w <= 0:
            if apply_density:
                self._refresh_player_footer_chrome()
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_tools_placement,
            )

            sync_trim_tools_placement(self)
            return

        host = self.ui
        left_min = left_panel_min_width(w, widget=host)

        if hasattr(self.ui, "left_panel") and self.ui.left_panel is not None:
            inner_lib_shut = False
            if hasattr(self, "_queue_on_left") and self._queue_on_left():
                rhs = getattr(self, "right_h_splitter", None)
                if rhs is not None:
                    rs = rhs.sizes()
                    inner_lib_shut = len(rs) >= 2 and int(rs[1]) <= 48
            if not inner_lib_shut:
                self.ui.left_panel.setMinimumWidth(left_min)
        # Queue min: Clips-style floor when open, PANE_FREED when shut — never a
        # blind 0 (that let the list/toolbar squash past MIN_QUEUE_*).
        if hasattr(self, "sync_queue_minimum"):
            self.sync_queue_minimum()

        # Clamp splitter sizes to new mins without resetting to comfort defaults.
        self._clamp_splitters_to_mins(left_min=left_min)
        # The clamp's setSizes becomes QSplitter's new ratio. Put the user's
        # shares back, or the next maximize grows the small-window floor.
        from steempeg.ui.portable_splitter_reveal import refit_shell_panes_for_window

        refit_shell_panes_for_window(self)

        if not apply_density:
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_tools_placement,
            )

            sync_trim_tools_placement(self)
            return

        # Portable has no splitters / Deck density — keep comfort chrome. Only the
        # Render + Clips Manager sheet *windows* scale to the shell footprint.
        if getattr(self, "_portable_shell", False):
            from steempeg.ui.ui_density import COMFORT

            dense = COMFORT
        else:
            dense = density_for_width(w, widget=host)
        prev = getattr(self, "_ui_density", None)
        # Ignore float scale — otherwise every resize pixel restyles the whole UI
        # and rebuilds queue cards (DWM ghosts + floating text scraps).
        if chrome_equal(prev, dense):
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_tools_placement,
            )

            sync_trim_tools_placement(self)
            return
        self._ui_density = dense
        self._apply_ui_density(dense)
        from steempeg.ui.player.controls.adaptive_trim_tools import (
            sync_trim_tools_placement,
        )

        sync_trim_tools_placement(self)

    def _on_main_splitter_moved(self, _pos: int = 0, _index: int = 0) -> None:
        """Debounce kiss-snap when Clips pushes into the player column."""
        self._on_right_h_splitter_moved()

    def _on_main_v_splitter_moved(self, _pos: int = 0, _index: int = 0) -> None:
        """Debounce-persist Desktop player↔settings dock height (not Like a Portable glue)."""
        if hasattr(self, "_desktop_render_layout_is_portable_like"):
            try:
                if self._desktop_render_layout_is_portable_like():
                    return
            except Exception:
                pass
        timer = getattr(self, "_main_v_persist_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self.ui if hasattr(self, "ui") else None)
            timer.setSingleShot(True)
            timer.setInterval(150)
            timer.timeout.connect(self._persist_desktop_main_v_splitter_sizes)
            self._main_v_persist_timer = timer
        timer.start()

    def _desktop_v_splitter_sizes_are_persistable(self, sizes) -> bool:
        """True when sizes look like a real Desktop neo dock, not dash-only glue."""
        if not sizes or len(sizes) < 2:
            return False
        if getattr(self, "is_theater", False) or getattr(self, "is_fullscreen", False):
            return False
        if getattr(self, "_portable_shell", False):
            return False
        if hasattr(self, "_desktop_render_layout_is_portable_like"):
            try:
                if self._desktop_render_layout_is_portable_like():
                    return False
            except Exception:
                pass
        bottom = int(sizes[1])
        if bottom <= 80:
            return False
        dash_h = 120
        if hasattr(self, "_dash_only_bottom_height"):
            try:
                dash_h = max(int(self._dash_only_bottom_height()), 1)
            except Exception:
                dash_h = 120
        # Glue / near-glue must not overwrite the Desktop preference.
        if bottom <= dash_h + 48:
            return False
        return True

    def _persist_desktop_main_v_splitter_sizes(self, sizes=None) -> None:
        """Save It's a Desktop v-dock sizes; ignore Portable-like glue heights."""
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None or not hasattr(self, "save_layout_setting"):
            return
        live = list(sizes) if sizes is not None else list(v_split.sizes())
        if not self._desktop_v_splitter_sizes_are_persistable(live):
            return
        self.save_layout_setting(
            "main_v_splitter_sizes", [int(live[0]), int(live[1])]
        )

    def _apply_desktop_main_v_splitter_sizes(self) -> None:
        """Restore saved Desktop v-dock (or a tall default) onto main_v_splitter."""
        from steempeg.ui.layout_defaults import (
            default_main_v_splitter_sizes,
            scale_main_v_splitter_sizes,
        )

        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return
        if hasattr(self, "_desktop_render_layout_is_portable_like"):
            try:
                if self._desktop_render_layout_is_portable_like():
                    return
            except Exception:
                pass
        ui = getattr(self, "ui", None)
        avail_w = int((ui.width() if ui is not None else 0) or 0)
        avail_h = int((ui.height() if ui is not None else 0) or 0)
        default_v = default_main_v_splitter_sizes(avail_w, avail_h, widget=ui)
        saved = default_v
        if hasattr(self, "get_layout_setting"):
            try:
                saved = self.get_layout_setting("main_v_splitter_sizes", default_v)
            except Exception:
                saved = default_v
        total = sum(v_split.sizes()) if sum(v_split.sizes()) > 0 else int(v_split.height() or 0)
        total = max(int(total), 1)
        v_split.setSizes(
            scale_main_v_splitter_sizes(saved, total, window_height=avail_h or total)
        )

    def _desktop_v_splitter_looks_minimal(self) -> bool:
        """True when the bottom dock is crushed / dash-height (not a real neo pane)."""
        v_split = getattr(self, "main_v_splitter", None)
        if v_split is None:
            return False
        sizes = v_split.sizes()
        if not sizes or len(sizes) < 2:
            return True
        bottom = int(sizes[1])
        if bottom <= 0:
            return True
        dash_h = 120
        if hasattr(self, "_dash_only_bottom_height"):
            try:
                dash_h = max(int(self._dash_only_bottom_height()), 1)
            except Exception:
                dash_h = 120
        return bottom <= dash_h + 48

    def _on_right_h_splitter_moved(self, _pos: int = 0, _index: int = 0) -> None:
        """Debounced snap: collapse queue / player scraps after drag ends.

        Never arm the timer while a handle drag is live — mid-hold free→close→reopen
        used to get ``sync_queue_minimum`` floor slapped on after 100ms pauses
        (scroll-up feel then sudden min-open). Snap is scheduled from drag-end instead.
        """
        if getattr(self, "_splitter_dragging", False):
            return
        # Hidden handles cannot be dragged. A Windows autostart also emits this
        # while the window is still hidden and only a few pixels wide. Either
        # one makes the snap kiss the player shut, and a hidden handle is 0px
        # wide, so the whole column disappears.
        if not self._kiss_snap_allowed():
            timer = getattr(self, "_right_h_snap_timer", None)
            if timer is not None:
                try:
                    timer.stop()
                except RuntimeError:
                    pass
            if getattr(self, "_shell_ratio_pending_drag", False):
                self._shell_ratio_pending_drag = False
                from steempeg.ui.portable_splitter_reveal import remember_shell_pane_ratio

                remember_shell_pane_ratio(self)
            return
        timer = getattr(self, "_right_h_snap_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self.ui if hasattr(self, "ui") else None)
            timer.setSingleShot(True)
            timer.setInterval(100)
            timer.timeout.connect(self._snap_right_h_splitter_after_drag)
            self._right_h_snap_timer = timer
        timer.start()

    def _kiss_snap_allowed(self) -> bool:
        """True when a handle drag can really be finishing.

        The snap is for a visible handle the user just let go of. It is not
        for layout math: hidden handles, or a window Windows has not shown yet.
        """
        ui = getattr(self, "ui", None)
        if ui is None:
            return False
        try:
            if not ui.isVisible():
                return False
        except RuntimeError:
            return False
        from steempeg.ui.portable_splitter_reveal import user_hides_shell_handles

        return not user_hides_shell_handles(self)

    def _snap_right_h_splitter_after_drag(self) -> None:
        """Finish a near-kiss: zero scrap panes. Never inflate the player back."""
        try:
            self._snap_right_h_splitter_after_drag_body()
        finally:
            if getattr(self, "_shell_ratio_pending_drag", False):
                self._shell_ratio_pending_drag = False
                from steempeg.ui.portable_splitter_reveal import remember_shell_pane_ratio

                remember_shell_pane_ratio(self)

    def _snap_right_h_splitter_after_drag_body(self) -> None:
        """Kiss scrap panes once a handle drag has settled."""
        if getattr(self, "_splitter_dragging", False):
            return
        if not self._kiss_snap_allowed():
            return
        rhs = getattr(self, "right_h_splitter", None)
        panel = getattr(self, "render_queue_panel", None)
        if rhs is None or panel is None:
            return
        if getattr(self, "is_theater", False) or getattr(self, "is_fullscreen", False):
            return
        sizes = rhs.sizes()
        if len(sizes) < 2:
            return
        total = sum(sizes) if sum(sizes) > 0 else int(rhs.width() or 0)
        player_w = int(sizes[0])
        inner_w = int(sizes[1])
        if total <= 0:
            return

        queue_w = (
            self._queue_pane_width() if hasattr(self, "_queue_pane_width") else inner_w
        )
        inner_is_queue = not bool(
            hasattr(self, "_queue_on_left") and self._queue_on_left()
        )
        inner_floor = (
            int(self._inner_pane_floor())
            if hasattr(self, "_inner_pane_floor")
            else 48
        )
        queue_floor = (
            int(self._queue_layout_floor())
            if hasattr(self, "_queue_layout_floor")
            else 48
        )

        # Inner pane below its floor → fully close that slot (no sub-floor scrap
        # for the next drag to unroll).
        if inner_w <= 0 or inner_w < inner_floor:
            if inner_w != 0:
                rhs.setSizes([max(int(total), 1), 0])
            if inner_is_queue:
                jobs = getattr(self, "render_queue", None)
                if jobs is not None and len(jobs) > 0:
                    self._queue_user_collapsed = True
                if hasattr(self, "_persist_queue_panel_open"):
                    self._persist_queue_panel_open(False)
            sizes = rhs.sizes()
            player_w = int(sizes[0]) if len(sizes) >= 2 else 0
            if 0 < player_w < 48:
                self.kiss_right_column_shut()
            self.sync_queue_minimum()
            return

        main = getattr(self.ui, "main_splitter", None)
        if (
            hasattr(self, "_queue_on_left")
            and self._queue_on_left()
            and main is not None
        ):
            main_sizes = main.sizes()
            if len(main_sizes) >= 2:
                outer_w = int(main_sizes[0])
                main_total = (
                    sum(main_sizes) if sum(main_sizes) > 0 else int(main.width() or 0)
                )
                if 0 < outer_w < queue_floor:
                    main.setSizes([0, max(int(main_total), 1)])
                    jobs = getattr(self, "render_queue", None)
                    if jobs is not None and len(jobs) > 0:
                        self._queue_user_collapsed = True
                    if hasattr(self, "_persist_queue_panel_open"):
                        self._persist_queue_panel_open(False)
                    self.sync_queue_minimum()
                    return
                queue_w = outer_w

        if inner_is_queue:
            self._queue_user_collapsed = False
            if hasattr(self, "_persist_queue_panel_open"):
                self._persist_queue_panel_open(True)
        elif queue_w >= queue_floor:
            self._queue_user_collapsed = False
            if hasattr(self, "_persist_queue_panel_open"):
                self._persist_queue_panel_open(True)
        # Player scrap between handles → complete the kiss.
        if 0 < player_w < 48:
            rhs.setSizes([0, max(int(total), 1)])
        else:
            live_q = int(queue_w)
            if live_q >= queue_floor:
                self.save_layout_setting("queue_panel_width", live_q)
        self.sync_queue_minimum()

    def _clamp_splitters_to_mins(self, *, left_min: int | None = None) -> None:
        """Keep Clips floor only — never re-inflate a kissed-away player column."""
        from steempeg.ui.layout_defaults import left_panel_min_width

        if left_min is None:
            w = int(self.ui.width() or 0) if getattr(self, "ui", None) else 0
            left_min = left_panel_min_width(w, widget=getattr(self, "ui", None)) if w else 360

        rhs = getattr(self, "right_h_splitter", None)
        # Only snap microscopic inner scraps shut. Do NOT push player back up to
        # PLAYER_COLUMN_FLOOR — that was the constant bounce/lag on kiss.
        if rhs is not None:
            sizes = rhs.sizes()
            total = sum(sizes) if sum(sizes) > 0 else int(rhs.width() or 0)
            if total > 0 and len(sizes) >= 2 and 0 < sizes[1] < 48:
                rhs.setSizes([max(int(total), 1), 0])

        main = getattr(self.ui, "main_splitter", None)
        if main is not None:
            sizes = main.sizes()
            total = sum(sizes)
            if total > 0 and len(sizes) >= 2:
                outer = int(sizes[0])
                queue_left = bool(
                    hasattr(self, "_queue_on_left") and self._queue_on_left()
                )
                outer_min = (
                    self._queue_layout_floor()
                    if queue_left and hasattr(self, "_queue_layout_floor")
                    else left_min
                )
                # Soft outer floor only when the right column still has room.
                # Allow a full kiss (right ≈ 0) without yanking outer back.
                # Collapsed queue (user-closed) must stay at 0.
                queue_collapsed = queue_left and (
                    bool(getattr(self, "_queue_user_collapsed", False))
                    or outer <= 48
                )
                if (
                    not queue_collapsed
                    and outer < outer_min
                    and sizes[1] > 48
                ):
                    outer = min(outer_min, max(0, total - 48))
                    right = total - outer
                    if outer != sizes[0] or right != sizes[1]:
                        main.setSizes([outer, right])
                elif queue_left and 0 < outer < 48:
                    main.setSizes([0, max(int(total), 1)])

        v_split = getattr(self, "main_v_splitter", None)
        if v_split is not None:
            from steempeg.ui.layout_defaults import (
                main_v_splitter_max_bottom,
                restore_v_splitter_sizes,
            )

            h = int(self.ui.height() or 0)
            sizes = v_split.sizes()
            total = sum(sizes) if sum(sizes) > 0 else v_split.height()
            portable_like = False
            if hasattr(self, "_desktop_render_layout_is_portable_like"):
                try:
                    portable_like = bool(self._desktop_render_layout_is_portable_like())
                except Exception:
                    portable_like = False
            if (
                not portable_like
                and h > 0
                and total > 0
                and len(sizes) >= 2
                and sizes[1] > 0
            ):
                max_bottom = main_v_splitter_max_bottom(h)
                if sizes[1] > max_bottom:
                    bottom = max_bottom
                    top = max(total - bottom, 200)
                    v_split.setSizes([top, bottom])
                elif sizes[1] < 160 and sizes[1] > 0:
                    # Extremely crushed bottom — nudge toward a sane restore ratio.
                    v_split.setSizes(restore_v_splitter_sizes(total))

    def apply_shell_side_layout(
        self, layout: str | None = None, *, restore_widths: bool = True
    ) -> None:
        """Place Library and Render Queue on the configured sides. Player stays center.

        Default: Library left, Queue right. ``queue_left`` swaps those two panes.
        Portable shell is unchanged (no side docks).
        """
        from steempeg.ui.settings_prefs import (
            SHELL_SIDE_QUEUE_LEFT,
            get_shell_side_layout,
            normalize_shell_side_layout,
            set_shell_side_layout,
        )

        if getattr(self, "_portable_shell", False):
            return
        ui = getattr(self, "ui", None)
        main = getattr(ui, "main_splitter", None) if ui is not None else None
        rhs = getattr(self, "right_h_splitter", None)
        lib = getattr(ui, "left_panel", None) if ui is not None else None
        queue = (
            self._queue_dock_widget()
            if hasattr(self, "_queue_dock_widget")
            else getattr(self, "render_queue_panel", None)
        )
        player = getattr(ui, "right_panel", None) if ui is not None else None
        if None in (main, rhs, lib, queue, player):
            return

        wanted = set_shell_side_layout(
            layout if layout is not None else get_shell_side_layout()
        )
        queue_left = wanted == SHELL_SIDE_QUEUE_LEFT
        already_left = False
        try:
            already_left = main.indexOf(queue) == 0
        except RuntimeError:
            already_left = False
        if already_left == queue_left:
            self._shell_queue_on_left = queue_left
            self.sync_shell_side_gutters()
            self._sync_queue_hover_after_sides()
            return

        lib_w = 0
        queue_w = 0
        try:
            if main.indexOf(lib) == 0 and main.sizes():
                lib_w = int(main.sizes()[0])
            elif rhs.indexOf(lib) >= 0 and len(rhs.sizes()) >= 2:
                lib_w = int(rhs.sizes()[rhs.indexOf(lib)])
        except RuntimeError:
            lib_w = int(lib.width() or 0)
        try:
            if rhs.indexOf(queue) >= 0 and len(rhs.sizes()) >= 2:
                queue_w = int(rhs.sizes()[rhs.indexOf(queue)])
            elif main.indexOf(queue) == 0 and main.sizes():
                queue_w = int(main.sizes()[0])
        except RuntimeError:
            queue_w = int(queue.width() or 0)
        if lib_w <= 0:
            lib_w = int(lib.width() or 0)
        if queue_w <= 0:
            queue_w = int(queue.width() or 0)

        timer = getattr(self, "_right_h_snap_timer", None)
        if timer is not None:
            timer.stop()
        main.blockSignals(True)
        rhs.blockSignals(True)
        try:
            queue.setParent(None)
            lib.setParent(None)
            if queue_left:
                rhs.addWidget(lib)
                main.insertWidget(0, queue)
            else:
                rhs.addWidget(queue)
                main.insertWidget(0, lib)
            if main.indexOf(rhs) < 0:
                main.addWidget(rhs)
            elif main.indexOf(rhs) != 1:
                main.insertWidget(1, rhs)
            main.setCollapsible(0, True)
            main.setCollapsible(1, True)
            rhs.setCollapsible(0, True)
            rhs.setCollapsible(1, True)
            lib.show()
            queue.show()
        finally:
            main.blockSignals(False)
            rhs.blockSignals(False)

        self._shell_queue_on_left = queue_left
        self.sync_shell_side_gutters()
        if hasattr(self, "rebind_splitter_handle_watchers"):
            try:
                self.rebind_splitter_handle_watchers()
            except Exception:
                logging.debug("splitter watcher rebind after side layout skipped", exc_info=True)
        if not restore_widths:
            if hasattr(self, "sync_queue_minimum"):
                self.sync_queue_minimum()
            if self._queue_hover_is_floating():
                self._set_queue_pane_width(0)
            self._sync_queue_hover_after_sides()
            self.apply_hidden_shell_splitter_handles()
            return

        main_total = sum(main.sizes()) if sum(main.sizes()) > 0 else int(main.width() or 0)
        main_total = max(int(main_total), 1)
        rhs_total = sum(rhs.sizes()) if sum(rhs.sizes()) > 0 else int(rhs.width() or 0)
        rhs_total = max(int(rhs_total), 1)
        queue_open = queue_w > 48
        applied_q = queue_w if queue_open else 0
        applied_lib = lib_w if lib_w > 48 else self._library_min_width()
        if queue_left:
            applied_q = min(applied_q, max(0, main_total - 80))
            main.setSizes([applied_q, max(main_total - applied_q, 1)])
            applied_lib = min(applied_lib, max(0, rhs_total - 48))
            rhs.setSizes([max(rhs_total - applied_lib, 0), applied_lib])
        else:
            applied_lib = min(applied_lib, max(0, main_total - 80))
            main.setSizes([applied_lib, max(main_total - applied_lib, 1)])
            applied_q = min(applied_q, max(0, rhs_total - 48))
            rhs.setSizes([max(rhs_total - applied_q, 0), applied_q])
        if hasattr(self, "sync_queue_minimum"):
            self.sync_queue_minimum()
        if self._queue_hover_is_floating():
            self._set_queue_pane_width(0)
        logging.info(
            "Shell side layout → %s (queue_left=%s)",
            normalize_shell_side_layout(wanted),
            queue_left,
        )
        self._sync_queue_hover_after_sides()
        self.apply_hidden_shell_splitter_handles()

    def sync_shell_side_gutters(self) -> None:
        """Keep handle-facing insets on Library and Queue after a side swap.

        Default: Queue gutter is on its left (player|queue), Library uses the
        right of ``verticalLayout_left``. Swapped: flip those so the handles
        do not sit flush on the pane chrome.
        """
        from steempeg.ui.layout_defaults import (
            QUEUE_SPLITTER_GUTTER,
            RIGHT_PANEL_BOTTOM_INSET,
            RIGHT_PANEL_SIDE_INSET,
        )

        # Fullscreen owns edge-to-edge layout — never re-apply dock gutters here.
        if bool(getattr(self, "is_fullscreen", False)):
            self.sync_player_wrap_insets()
            return

        queue_left = bool(hasattr(self, "_queue_on_left") and self._queue_on_left())
        gutter = int(QUEUE_SPLITTER_GUTTER)

        queue = getattr(self, "render_queue_panel", None)
        if queue is not None and hasattr(queue, "set_splitter_gutter_side"):
            try:
                queue.set_splitter_gutter_side("right" if queue_left else "left")
            except RuntimeError:
                pass

        left_lay = getattr(getattr(self, "ui", None), "verticalLayout_left", None)
        if left_lay is not None:
            if queue_left:
                left_lay.setContentsMargins(gutter, 0, 0, 0)
            else:
                left_lay.setContentsMargins(0, 0, gutter, 0)

        # Player stays in the middle. A docked neighbour keeps the 12px inset
        # on the player's left. A window edge does not: appContent already
        # has the same air the library uses on its outer side.
        ui = getattr(self, "ui", None)
        right_panel = getattr(ui, "right_panel", None) if ui is not None else None
        right_layout = right_panel.layout() if right_panel is not None else None
        if right_layout is not None:
            from steempeg.ui.layout_defaults import shell_edge_inset

            hover = False
            check = getattr(self, "_queue_hover_is_floating", None)
            if callable(check):
                try:
                    hover = bool(check())
                except Exception:
                    hover = False
            if hover and queue_left:
                # Queue slot is shut, so the player is the left window edge.
                left_inset = 0
            elif hover:
                left_inset = int(shell_edge_inset(ui))
            else:
                left_inset = int(RIGHT_PANEL_SIDE_INSET)
            right_layout.setContentsMargins(
                left_inset, 0, 0, RIGHT_PANEL_BOTTOM_INSET
            )
        self.sync_player_wrap_insets()

    def sync_player_wrap_insets(self, *, theater: bool | None = None) -> None:
        """Keep player + old Render Settings off the hover edge (same inset as clips)."""
        wrap = getattr(self, "right_content_wrap", None)
        lay = wrap.layout() if wrap is not None else None
        if lay is None:
            return
        from steempeg.ui.layout_defaults import player_wrap_side_margins, shell_edge_inset

        if theater is None:
            theater = bool(getattr(self, "is_theater", False))
        ui = getattr(self, "ui", None)
        theater_right = shell_edge_inset(ui)
        queue_left = False
        if hasattr(self, "_queue_on_left"):
            try:
                queue_left = bool(self._queue_on_left())
            except Exception:
                queue_left = False
        hover = False
        check = getattr(self, "_queue_hover_is_floating", None)
        if callable(check):
            try:
                hover = bool(check())
            except Exception:
                hover = False
        lay.setContentsMargins(
            *player_wrap_side_margins(
                hover_floating=hover,
                queue_on_left=queue_left,
                theater=bool(theater),
                fullscreen=bool(getattr(self, "is_fullscreen", False)),
                theater_right=theater_right,
            )
        )

    def refresh_shell_side_layout(self, layout: str | None = None) -> None:
        self.apply_shell_side_layout(layout, restore_widths=True)

    def _queue_hover_is_floating(self) -> bool:
        """True while Hover Queue mode is on (even if suspended for immersive).

        Use ``_enabled``, not ``is_enabled()`` — suspend hides the hotspot for
        fullscreen/theatre but must not re-apply the docked splitter gutter.
        """
        ctrl = getattr(self, "_queue_hover", None)
        return ctrl is not None and bool(getattr(ctrl, "_enabled", False))

    def _sync_queue_hover_after_sides(self) -> None:
        """After Library↔Queue side swap: rebind Hover edge + which handle is hidden.

        Hover hides the *queue* splitter handle. After a swap the queue moves
        between ``main_splitter`` and ``right_h_splitter`` — without a resync the
        old hide sticks (handle stuck on the left edge) and the player|Clips
        handle stays missing.
        """
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is None:
            return
        try:
            ctrl.sync_side()
        except Exception:
            logging.debug("queue hover side sync skipped", exc_info=True)
        if not self._queue_hover_is_floating():
            return
        main = getattr(getattr(self, "ui", None), "main_splitter", None)
        rhs = getattr(self, "right_h_splitter", None)
        setter = getattr(self, "_set_splitter_handle_visible", None)
        # Restore both dock handles, then hide only the current queue side.
        for splitter in (main, rhs):
            if splitter is None:
                continue
            try:
                live = int(splitter.handleWidth() or 0)
                saved = int(getattr(self, "_queue_hover_saved_handle_w", 0) or 0)
                width = saved if saved > 0 else (live if live > 0 else 6)
                splitter.setHandleWidth(width)
                if callable(setter):
                    setter(splitter, True, 1)
                handle = splitter.handle(1) if splitter.count() >= 2 else None
                if handle is not None:
                    handle.setVisible(True)
            except RuntimeError:
                pass
        try:
            ctrl._set_queue_handle_visible(False)
        except Exception:
            logging.debug("queue hover handle rebind skipped", exc_info=True)
        try:
            from steempeg.ui.portable_splitter_reveal import restore_shell_splitter_cursors

            restore_shell_splitter_cursors(self)
        except Exception:
            logging.debug("splitter cursor restore after side sync skipped", exc_info=True)
        # Handle width restore can replace QSplitterHandle widgets — Stage B
        # filters must follow or Queue-left falls back to native bounce.
        if hasattr(self, "rebind_splitter_handle_watchers"):
            try:
                self.rebind_splitter_handle_watchers()
            except Exception:
                logging.debug("splitter watcher rebind after side sync skipped", exc_info=True)

    def apply_queue_hover(self, enabled: bool | None = None) -> None:
        """Float Render Queue as an edge slide-out, or dock it back in the splitter."""
        from steempeg.ui.settings_prefs import get_queue_hover, set_queue_hover

        if getattr(self, "_portable_shell", False):
            return
        wanted = set_queue_hover(enabled if enabled is not None else get_queue_hover())
        ctrl = getattr(self, "_queue_hover", None)
        if ctrl is None:
            from steempeg.ui.queue_hover import QueueHoverController

            ctrl = QueueHoverController(self)
            self._queue_hover = ctrl
            panel = getattr(self, "render_queue_panel", None)
            if panel is not None and hasattr(panel, "pin_toggled"):
                panel.pin_toggled.connect(ctrl.set_pinned)
        immersive = bool(getattr(self, "is_theater", False)) or bool(
            getattr(self, "is_fullscreen", False)
        )
        ctrl.set_enabled(wanted)
        if wanted and immersive:
            ctrl.set_suspended(True)
        if hasattr(self, "sync_shell_side_gutters"):
            self.sync_shell_side_gutters()
        from PySide6.QtCore import QTimer

        QTimer.singleShot(0, ctrl.sync_geometry)
        host = getattr(ctrl, "_host", None)
        host_name = host.objectName() if host is not None else "?"
        logging.info("Queue hover → %s (host=%s)", wanted, host_name)

    def refresh_queue_hover(self, enabled: bool | None = None) -> None:
        self.apply_queue_hover(enabled)

    def apply_desktop_shell_tools_placement(self, enabled: bool | None = None) -> None:
        """Desktop: About / Updates / Settings / Dev in title bar or library footer.

        Stock = footer. Pref ON mirrors Portable title-bar tools. Portable always
        keeps title-bar tools; theatre hides footer tools only.
        """
        from steempeg.ui.settings_prefs import (
            get_desktop_shell_tools_in_title_bar,
            set_desktop_shell_tools_in_title_bar,
        )

        portable = bool(getattr(self, "_portable_shell", False))
        theater = bool(getattr(self, "is_theater", False))
        if portable:
            in_title = True
        else:
            in_title = set_desktop_shell_tools_in_title_bar(
                enabled
                if enabled is not None
                else get_desktop_shell_tools_in_title_bar()
            )

        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        if tb is not None and hasattr(tb, "set_shell_tools_visible"):
            tb.set_shell_tools_visible(in_title)

        show_footer_tools = (not portable) and (not in_title) and (not theater)
        ui = getattr(self, "ui", None)
        for name in ("btn_about", "btn_update_check", "btn_settings"):
            btn = getattr(ui, name, None) if ui is not None else None
            if btn is not None:
                btn.setVisible(show_footer_tools)
        # Dev follows the same placement (footer vs title bar).
        if hasattr(self, "_refresh_dev_button_visibility"):
            self._refresh_dev_button_visibility()

    def refresh_desktop_shell_tools_placement(self, enabled: bool | None = None) -> None:
        self.apply_desktop_shell_tools_placement(enabled)

    def _set_queue_pane_width(self, queue_w: int) -> None:
        """Set Render Queue's splitter slot to ``queue_w`` (0 = closed)."""
        from steempeg.ui.layout_defaults import PLAYER_COLUMN_FLOOR

        queue_w = max(0, int(queue_w))
        splitter, idx = self._queue_splitter_and_index()
        if splitter is None or idx < 0:
            return
        sizes = list(splitter.sizes())
        live = int(splitter.width() or 0)
        summed = int(sum(sizes) if sizes else 0)
        total = max(live, summed, 1)
        queue_w = min(queue_w, max(0, total - 1))
        other = max(total - queue_w, 1 if queue_w <= 0 else 0)
        if idx == 0:
            # Outer pane: keep a usable player column inside the rest.
            if queue_w > 0:
                max_q = max(0, total - PLAYER_COLUMN_FLOOR)
                queue_w = min(queue_w, max_q)
                other = max(total - queue_w, 1)
            splitter.setSizes([queue_w, other])
        else:
            splitter.setSizes([other, queue_w])
        if hasattr(self, "sync_queue_minimum"):
            self.sync_queue_minimum()

    def _close_queue_pane(self) -> None:
        self._set_queue_pane_closed(True)

    def _set_queue_pane_closed(self, closed: bool) -> None:
        if self._queue_hover_is_floating():
            ctrl = getattr(self, "_queue_hover", None)
            if closed:
                if ctrl is not None:
                    ctrl.conceal()
                self._set_queue_pane_width(0)
                return
            if ctrl is not None:
                ctrl.reveal()
                return
        if closed:
            self._set_queue_pane_width(0)
            return
        if hasattr(self, "_open_queue_in_right_splitter"):
            self._open_queue_in_right_splitter()

    def _open_queue_in_right_splitter(self) -> None:
        """Open the queue pane to the last saved width (else layout default)."""
        if self._queue_hover_is_floating():
            ctrl = getattr(self, "_queue_hover", None)
            if ctrl is not None:
                ctrl.reveal()
            return
        from steempeg.ui.layout_defaults import (
            PLAYER_COLUMN_FLOOR,
            queue_panel_min_width,
            queue_panel_open_width,
        )

        splitter, idx = self._queue_splitter_and_index()
        panel = getattr(self, "render_queue_panel", None)
        if splitter is None or idx < 0 or panel is None:
            return
        sizes = splitter.sizes()
        live = int(splitter.width() or 0)
        summed = int(sum(sizes) if sizes else 0)
        total = max(live, summed, 1)
        win_w = int(self.ui.width() or 0) if getattr(self, "ui", None) else 0
        ideal = queue_panel_open_width(win_w, total_splitter=total) if win_w else 380
        min_q = queue_panel_min_width(win_w, widget=getattr(self, "ui", None)) if win_w else 320
        saved = self.get_layout_setting("queue_panel_width", None)
        queue_w = ideal
        if saved is not None:
            try:
                saved_w = int(saved)
            except (TypeError, ValueError):
                saved_w = 0
            if saved_w > 48:
                queue_w = max(min_q, saved_w)
        if idx == 0:
            rhs = getattr(self, "right_h_splitter", None)
            inner_w = 0
            handle = 6
            if rhs is not None and len(rhs.sizes()) >= 2:
                inner_w = int(rhs.sizes()[1]) if int(rhs.sizes()[1]) > 48 else 0
            if hasattr(self, "_right_handle_width"):
                try:
                    handle = int(self._right_handle_width())
                except Exception:
                    handle = 6
            max_q = max(0, total - PLAYER_COLUMN_FLOOR - inner_w - handle)
        else:
            max_q = max(0, total - PLAYER_COLUMN_FLOOR)
        if max_q < 80:
            return
        queue_w = max(min_q, min(int(queue_w), max_q))
        self._set_queue_pane_width(queue_w)
        if queue_w > 48:
            self.save_layout_setting("queue_panel_width", int(queue_w))

    def _player_chrome_icon_size(self, dense=None) -> int:
        """Theater / fullscreen / trim chip glyph size — identical for all of them.

        Comfort chip 40 → 22px; compact 28 → 15px. Linear so restoring a wide
        window actually grows the glyph again (the old max(14, chip-18) floor
        left icons stuck at 14px until ~1520px wide).
        """
        if dense is None:
            dense = getattr(self, "_ui_density", None)
        chip = int(getattr(dense, "chrome_chip", 40) or 40)
        return max(12, int(round(chip * 22 / 40)))

    def _sync_chrome_button_icon_size(self, btn, icon_sz: int | None = None) -> None:
        if btn is None or not hasattr(btn, "setIconSize"):
            return
        if btn.icon().isNull():
            return
        from PySide6.QtCore import QSize

        sz = self._footer_interface_scale().pixels(
            icon_sz if icon_sz is not None else self._player_chrome_icon_size()
        )
        btn.setIconSize(QSize(sz, sz))

    def _apply_theater_button_icon(self, *, closed: bool = False) -> None:
        """Theatre icon: same height as fullscreen, full purple plate (may be wider)."""
        btn = getattr(self, "btn_theater", None)
        if btn is None:
            return
        from PySide6.QtCore import QSize
        from steempeg.ui.icon_assets import theater_mode_icon

        sz = self._footer_interface_scale().pixels(self._player_chrome_icon_size())
        icon = theater_mode_icon(sz, closed=closed)
        btn.setIcon(icon)
        sizes = icon.availableSizes()
        if sizes:
            btn.setIconSize(sizes[0])
        else:
            btn.setIconSize(QSize(sz, sz))

    def _apply_fullscreen_button_icon(self, *, fullscreen: bool | None = None) -> None:
        """Enter vs exit fullscreen glyph — same chrome size as theater/trim chips."""
        btn = getattr(self, "btn_fullscreen", None)
        if btn is None:
            ui = getattr(self, "ui", None)
            btn = getattr(ui, "btn_fullscreen", None) if ui is not None else None
        if btn is None:
            return
        if fullscreen is None:
            fullscreen = bool(getattr(self, "is_fullscreen", False))
        asset = "btn_exit_fullscreen.png" if fullscreen else "btn_fullscreen.png"
        path = get_resource_path(asset)
        if os.path.exists(path):
            btn.setIcon(QIcon(path))
            btn.setText("")
            self._sync_chrome_button_icon_size(btn)
        elif not fullscreen:
            enter = get_resource_path("btn_fullscreen.png")
            if os.path.exists(enter):
                btn.setIcon(QIcon(enter))
                btn.setText("")
                self._sync_chrome_button_icon_size(btn)
        btn.setToolTip(
            "Exit Full Screen (Press ESC)"
            if fullscreen
            else "Full Screen (Press ESC to exit)"
        )

    def _apply_ui_density(self, dense):
        """Apply one density to every pane (portable / forced comfort path)."""
        self._ui_density = dense
        self._ui_density_library = dense
        self._ui_density_player = dense
        self._ui_density_queue = dense
        self._apply_library_density(dense)
        self._apply_player_density(dense)
        self._apply_queue_density(dense)

    def _apply_library_footer_button(self, btn, style: str) -> None:
        """About / Check for updates / Settings — no QDialog default/focus ring."""
        from PySide6.QtWidgets import QSizePolicy

        _theme_style(btn, style)
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAutoDefault(False)
        btn.setDefault(False)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _library_footer_style_for_density(self, dense):
        """Secondary footer-row QSS — stock gray on Default, theme tokens on TrueDark."""
        from steempeg.ui import ui_theme as ut

        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            return ut.footer_button_stylesheet(dense)
        return f"""
            QPushButton {{
                background-color: #383838; color: #ffffff; border: 2px solid #444444;
                border-radius: {dense.footer_radius}px; font-family: {tok.FONT_APP};
                font-weight: bold; font-size: {dense.footer_font}px; padding: {dense.footer_pad};
                min-height: {dense.footer_min_h}px; outline: none;
            }}
            QPushButton:hover {{ background-color: #404040; border: 2px solid #6b5a8e; }}
            QPushButton:pressed {{ background-color: #3a324a; border: 2px solid #b29ae7; }}
            QPushButton:disabled {{ background-color: #222222; color: #555555; border: 2px solid #2d2d2d; }}
            QPushButton:focus, QPushButton:default {{
                background-color: #383838; color: #ffffff; border: 2px solid #444444; outline: none;
            }}
            QPushButton::menu-indicator {{ image: none; }}
        """

    def _apply_library_footer_theme(self, dense) -> None:
        """About / Settings / Folder / Refresh — theme-aware footer chrome."""
        from steempeg.ui.ui_density import (
            folder_button_label,
            settings_button_label,
            updates_button_label,
        )

        footer_style = self._library_footer_style_for_density(dense)
        self._footer_unified_style = footer_style
        btn_about = getattr(self.ui, "btn_about", None)
        btn_update = getattr(self.ui, "btn_update_check", None)
        btn_settings = getattr(self.ui, "btn_settings", None)
        if btn_about is not None:
            self._apply_library_footer_button(btn_about, footer_style)
        if btn_update is not None:
            self._apply_library_footer_button(btn_update, footer_style)
            btn_update.setText(updates_button_label(dense))
            btn_update.setToolTip("Check for updates")
        if btn_settings is not None:
            self._apply_library_footer_button(btn_settings, footer_style)
            btn_settings.setText(settings_button_label(dense))
            btn_settings.setToolTip("Settings")
        btn_dev = getattr(self.ui, "btn_dev", None)
        if btn_dev is not None:
            self._apply_library_footer_button(btn_dev, footer_style)
        picker = getattr(self, "folder_picker", None)
        if picker is not None and hasattr(picker, "apply_density"):
            picker.apply_density(dense)
            folders = getattr(self, "clips_folders", None) or []
            n = len(folders) if folders else 0
            if hasattr(self, "update_folder_button_label"):
                self.update_folder_button_label()
            else:
                picker.set_folder_label(folder_button_label(max(n, 1) if n else 0, dense))
        refresh = getattr(self, "btn_refresh", None)
        if refresh is not None and hasattr(refresh, "apply_density"):
            refresh.apply_density(dense)

    def _apply_library_add_button_theme(self, dense) -> None:
        """Library + tab — stock gray on Default, elevated tab tone on TrueDark."""
        from steempeg.ui import ui_theme as ut

        add_btn = getattr(self, "btn_library_add", None)
        if add_btn is None:
            return
        sz = dense.add_tab_size
        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            _theme_style(add_btn, ut.add_library_panel_button_stylesheet(dense))
            return
        add_btn.setFixedSize(sz, sz)
        _theme_style(add_btn, f"""
            QPushButton {{
                background-color: #2d2d2d; color: #ffffff; border: 1px solid #353535;
                border-radius: {dense.tab_radius}px; font-weight: 800;
                font-size: {18 if not dense.compact else 14}px; padding: 0px;
                min-width: {sz}px; max-width: {sz}px;
                min-height: {sz}px; max-height: {sz}px;
            }}
            QPushButton:hover {{ background-color: #3a3a3a; border-color: #6b5a8e; }}
        """)

    def _apply_library_density(self, dense):
        """Clips Manager + footer chrome from the left pane's density."""
        from steempeg.ui.ui_density import tab_label

        # --- Library tabs ---
        tabs = getattr(self, "_library_tabs", None) or {}
        for mode, tab in tabs.items():
            if hasattr(tab, "set_label"):
                tab.set_label(tab_label(mode, dense))
            if hasattr(tab, "apply_density"):
                tab.apply_density(dense)
        self._apply_library_add_button_theme(dense)

        # --- Left toolbar ---
        outer = getattr(self, "_left_toolbar_outer", None)
        if outer is not None:
            outer.setContentsMargins(dense.toolbar_margin_h, 0, dense.toolbar_margin_h, 0)
        pill_lay = getattr(self, "_top_pill_layout", None)
        if pill_lay is not None:
            pill_lay.setContentsMargins(
                dense.toolbar_pad_h, dense.toolbar_pad_v, dense.toolbar_pad_h, dense.toolbar_pad_v
            )
            # Match Render Queue View-plug spacing (View · track · count).
            pill_lay.setSpacing(6 if dense.compact else 8)
        for attr in ("_lbl_view", "_lbl_sorting"):
            lbl = getattr(self, attr, None)
            if lbl is not None:
                lbl.setVisible(not dense.compact)
                if attr == "_lbl_sorting":
                    _theme_style(
                        lbl,
                        f"color: #777777; font-weight: bold; font-size: {dense.toolbar_label_font}px;",
                    )
        from steempeg.ui.ui_density import toolbar_mega_pill_style

        lib_pill = getattr(self, "library_toolbar_pill", None)
        if lib_pill is not None:
            _theme_style(
                lib_pill,
                toolbar_mega_pill_style(dense, object_name="libraryToolbarPill"),
            )
        chrome = getattr(self, "view_mode_chrome", None)
        if chrome is not None:
            # Keep chrome mode in sync with the active panel before restyle.
            mode = getattr(self, "_clips_view_mode", None) or getattr(
                self, "current_view_mode", "grid"
            )
            panel = getattr(self, "_library_panel_mode", "clips")
            if panel == "rendered":
                mode = getattr(self, "_rendered_view_mode", "grid")
            elif panel == "screenshots":
                mode = "grid"
            chrome.set_mode(mode, emit=False)
            chrome.set_grid_only(panel == "screenshots")
            chrome.apply_density(dense)
            self.toggle_style_active = chrome.toggle_style_active
            self.toggle_style_inactive = chrome.toggle_style_inactive
        else:
            count = getattr(self, "lbl_clip_count", None)
            if count is not None:
                _theme_style(
                    count,
                    f"color: #888888; font-weight: bold; font-size: {dense.toolbar_label_font}px;",
                )
            from steempeg.ui.ui_density import (
                view_toggle_button_styles,
                view_toggle_track_style,
            )

            toggle_track = getattr(self, "toggle_pill", None)
            if toggle_track is not None:
                _theme_style(toggle_track, view_toggle_track_style(dense))
            self.toggle_style_active, self.toggle_style_inactive = view_toggle_button_styles(dense)
            mode = getattr(self, "_clips_view_mode", None) or getattr(
                self, "current_view_mode", "grid"
            )
            if hasattr(self, "btn_view_grid") and hasattr(self, "btn_view_list"):
                if mode == "list":
                    _theme_style(self.btn_view_list, self.toggle_style_active)
                    _theme_style(self.btn_view_grid, self.toggle_style_inactive)
                else:
                    _theme_style(self.btn_view_grid, self.toggle_style_active)
                    _theme_style(self.btn_view_list, self.toggle_style_inactive)

        search_btn = getattr(self, "btn_search_pill", None)
        if search_btn is not None and hasattr(search_btn, "apply_density"):
            search_btn.apply_density(dense)

        tags_btn = getattr(self, "btn_tags_pill", None)
        if tags_btn is not None and hasattr(tags_btn, "apply_density"):
            tags_btn.apply_density(dense)

        filt = getattr(self, "btn_filter_pill", None)
        if filt is not None and hasattr(filt, "apply_density"):
            filt.apply_density(dense)

        combo = getattr(self, "combo_sort", None)
        if combo is not None:
            from steempeg.ui.widgets.combo_chrome import fit_combo_popup_to_contents

            _theme_style(combo, compact_combo_stylesheet(settings_popup=True, dense=dense))
            apply_dark_combo_popup(combo, dense=dense)
            fnt = combo.font()
            from steempeg.ui.design_tokens import pin_ui_font
            from PySide6.QtGui import QFont as _QF

            fnt = pin_ui_font(
                fnt, pixel_size=int(dense.footer_font), weight=_QF.Weight.Bold
            )
            combo.setFont(fnt)
            if hasattr(self, "_sync_sort_combo_for_panel"):
                self._sync_sort_combo_for_panel()
            fit_combo_popup_to_contents(combo)

        # List view fixed columns: Deck can't fit Type+Date+Duration at comfort widths.
        table = getattr(self.ui, "table_clips", None)
        if table is not None and table.columnCount() >= 4:
            if dense.compact:
                table.setColumnWidth(1, 0)  # Type — hide
                table.setColumnHidden(1, True)
                table.setColumnWidth(2, 110)  # Date
                table.setColumnWidth(3, 70)  # Duration
            else:
                table.setColumnHidden(1, False)
                table.setColumnWidth(1, 100)
                table.setColumnWidth(2, 160)
                table.setColumnWidth(3, 100)

        # --- Footer ---
        self._apply_library_footer_theme(dense)

    def _apply_player_density(self, dense):
        """Player column + export settings chrome from the center pane's density."""
        from steempeg.ui.ui_density import NEO_NAV_COMFORT, NEO_NAV_COMPACT

        # --- Neo settings sidebar ---
        neo = getattr(self, "_neo_sidebar", None)
        if neo is not None:
            if getattr(self, "_portable_neo_chrome_on", False):
                from steempeg.ui.portable.sheets import _PORTABLE_NEO_SIDEBAR_W

                neo.setFixedWidth(_PORTABLE_NEO_SIDEBAR_W)
            else:
                neo.setFixedWidth(dense.neo_sidebar_w)
        neo_lay = getattr(self, "_neo_sidebar_layout", None)
        if neo_lay is not None:
            if getattr(self, "_portable_neo_chrome_on", False):
                from steempeg.ui.portable.sheets import _PORTABLE_NEO_SIDEBAR_MARGINS

                neo_lay.setContentsMargins(*_PORTABLE_NEO_SIDEBAR_MARGINS)
            else:
                m = int(round(6 + (10 - 6) * dense.scale))
                t = int(round(8 + (15 - 8) * dense.scale))
                neo_lay.setContentsMargins(m, t, m, t)
                neo_lay.setSpacing(int(round(6 + (10 - 6) * dense.scale)))
        nav_names = NEO_NAV_COMPACT if dense.compact else NEO_NAV_COMFORT
        from steempeg.ui import ui_theme as ut

        pill = ut.neo_nav_pill_stylesheet()
        from steempeg.ui.icon_assets import neo_nav_tab_icon

        icon_sz = max(10, int(getattr(dense, "neo_nav_icon", 16) or 16))
        icon_gap = max(0, int(getattr(dense, "neo_nav_icon_gap", 8) or 0))
        icon_qsize = QSize(icon_sz + icon_gap, icon_sz)
        for i, btn in enumerate(getattr(self, "neo_nav_buttons", []) or []):
            if i < len(nav_names):
                btn.setText(nav_names[i])
            btn.setIcon(neo_nav_tab_icon(i, icon_sz, trailing_gap=icon_gap))
            btn.setIconSize(icon_qsize)
            _theme_style(btn, pill)

        # --- Player transport ---
        for btn, w, h in (
            (getattr(self.ui, "btn_skip_back", None), dense.skip_w, dense.skip_h),
            (getattr(self.ui, "btn_skip_forward", None), dense.skip_w, dense.skip_h),
            (getattr(self.ui, "btn_play", None), dense.play_w, dense.play_h),
        ):
            if btn is not None:
                btn.setMinimumSize(w, h)

        # Player header title cluster / status / action chips (was fixed 24/8/30).
        try:
            from steempeg.ui.player_header_layout import apply_player_header_density

            apply_player_header_density(self, dense)
        except Exception:
            pass

        try:
            from steempeg.ui.layout_defaults import apply_player_layout_mode

            apply_player_layout_mode(self)
        except Exception:
            pass

        chip = dense.chrome_chip
        chip_r = chip // 2
        # Same face for theater + fullscreen + trim chips. Scale with the chip
        # (was max(14, chip-18) which froze icons at 14px until ~1520px wide).
        icon_sz = self._player_chrome_icon_size(dense)
        chip_qss = f"""
            QPushButton {{
                background: transparent;
                border-radius: {chip_r}px;
                border: none;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 40);
            }}
            QPushButton:pressed {{
                background: rgba(255, 255, 255, 60);
            }}
        """
        marker_qss = f"""
            QPushButton {{
                background: transparent;
                border: none;
            }}
            QPushButton:hover {{
                background: rgba(255, 255, 255, 30);
                border-radius: {max(6, chip_r // 3)}px;
            }}
            QPushButton:pressed {{
                background: rgba(255, 255, 255, 50);
            }}
        """
        for attr in (
            "btn_theater",
            "btn_fullscreen",
            "btn_clipcut1",
            "btn_clipcut2",
            "btn_clipcutback",
            "btn_trim_advanced",
        ):
            b = getattr(self, attr, None) or getattr(self.ui, attr, None)
            if b is not None and hasattr(b, "setFixedSize"):
                b.setFixedSize(chip, chip)
                _theme_style(b, chip_qss)
                if attr == "btn_theater" and hasattr(self, "_apply_theater_button_icon"):
                    self._apply_theater_button_icon(
                        closed=bool(getattr(self, "is_theater", False))
                    )
                elif attr == "btn_fullscreen" and hasattr(
                    self, "_apply_fullscreen_button_icon"
                ):
                    self._apply_fullscreen_button_icon(
                        fullscreen=bool(getattr(self, "is_fullscreen", False))
                    )
                else:
                    self._sync_chrome_button_icon_size(b, icon_sz)

        for attr in ("btn_add_marker", "btn_marker_settings", "btn_screenshot"):
            b = getattr(self, attr, None) or getattr(self.ui, attr, None)
            if b is not None and hasattr(b, "setFixedSize"):
                b.setFixedSize(chip, chip)
                if attr in ("btn_add_marker", "btn_marker_settings"):
                    _theme_style(b, chip_qss)
                else:
                    _theme_style(b, marker_qss)
                self._sync_chrome_button_icon_size(b, icon_sz)
        try:
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_advanced_button_style,
            )

            sync_trim_advanced_button_style(self)
        except Exception:
            pass

        for ctrl_attr in ("volume_control", "speed_control"):
            ctrl = getattr(self, ctrl_attr, None)
            if ctrl is not None and hasattr(ctrl, "apply_density"):
                ctrl.apply_density(dense)

        # Pill frames around theater/fullscreen / markers stay circular-ish
        pill_frame_qss = ut.player_chrome_pill_stylesheet(radius=chip_r)
        for pill_attr in ("pill_container", "trim_tools_pill", "marker_pill"):
            frame = getattr(self, pill_attr, None)
            if frame is not None:
                frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                _theme_style(frame, pill_frame_qss)

        # Sync press-feedback rest sizes after transport icon/min changes.
        from steempeg.ui.widgets.press_feedback import (
            install_press_feedback,
            install_render_chrome_press_feedback,
        )

        for attr in ("btn_play", "btn_skip_back", "btn_skip_forward"):
            b = getattr(self.ui, attr, None)
            if b is not None:
                install_press_feedback(b).sync_rest_icon_size()
        try:
            install_render_chrome_press_feedback(self)
        except Exception:
            pass

        # --- Render settings (Source / Video / Audio / Export) ---
        from steempeg.ui.render_panel import apply_settings_panel_density

        apply_settings_panel_density(self.ui, dense)
        if hasattr(self, "right_scroll") and self.right_scroll is not None:
            from PySide6.QtCore import Qt as _Qt

            self.right_scroll.setHorizontalScrollBarPolicy(
                _Qt.ScrollBarPolicy.ScrollBarAlwaysOff
            )

        # --- Render status dashboard ---
        self._apply_render_dashboard_density(dense)
        if self._footer_interface_scale().factor != 1:
            self._apply_footer_interface_scale(dense=dense)

    def _apply_queue_density(self, dense):
        """Render queue chrome from the right pane's density."""
        panel = getattr(self, "render_queue_panel", None)
        if panel is not None and hasattr(panel, "apply_density"):
            panel.apply_density(dense)

    def _apply_render_dashboard_density(self, dense, *, scale_only: bool = False) -> None:
        dash = getattr(self, "render_dashboard", None)
        if dash is None:
            return
        scale = self._footer_interface_scale()
        px = scale.pixels
        if not dash.objectName():
            dash.setObjectName("renderDashboard")
        lay = dash.layout()
        if lay is not None:
            lay.setContentsMargins(
                px(dense.dash_margin_h),
                px(dense.dash_margin_v),
                px(dense.dash_margin_h),
                px(dense.dash_margin_v),
            )
            lay.setSpacing(px(dense.dash_spacing))
        # Gap between summary row and progress bar — was stuck at 12px forever.
        header = getattr(self, "_dash_header_block", None)
        if header is not None:
            header.setSpacing(px(dense.dash_spacing))
        btn_row = getattr(self, "_dash_btn_row", None)
        if btn_row is not None:
            btn_row.setSpacing(px(8 if dense.compact else 12))
        # Keep a stable card radius (not tied to button height).
        dash_r = px(10 if dense.compact else 12)
        from steempeg.ui import ui_theme as ut

        if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
            _theme_style(
                dash,
                ut.elevated_panel_stylesheet(object_name="renderDashboard")
                + " QFrame#renderDashboard QLabel { border: none; background: transparent; }",
            )
        else:
            _theme_style(
                dash,
                f"QFrame#renderDashboard {{ background-color: #2d2d2d; border: 1px solid #353535; "
                f"border-radius: {dash_r}px; }}"
                f"QFrame#renderDashboard QLabel {{ border: none; background: transparent; }}",
            )
        _status_font = "font-family: " + tok.FONT_APP + ";"
        bottom_text = getattr(self, "bottom_text_label", None)
        if bottom_text is not None:
            _theme_style(
                bottom_text,
                f"color: #e0e0e0; font-size: {px(dense.dash_font)}px; font-weight: bold; {_status_font}",
            )
            if dense.compact:
                bottom_text.setMaximumHeight(px(dense.dash_font + 6))
            else:
                bottom_text.setMaximumHeight(16777215)
            parts = getattr(self, "_bottom_summary_parts", None)
            if parts and hasattr(self, "_apply_bottom_summary"):
                p_prefix, p_vendor, p_suffix, p_full = parts
                self._apply_bottom_summary(
                    p_prefix, p_vendor, p_suffix, full_text=p_full
                )
        # Preserve Ready/Rendering colour — density used to wipe it to default white.
        status_color = getattr(self, "_status_indicator_color", None)
        if not status_color:
            dot = getattr(self, "status_dot", None)
            cur = (dot.styleSheet() if dot is not None else "") or ""
            status_color = "#4CAF50"
            if "background-color:" in cur:
                try:
                    status_color = cur.split("background-color:")[1].split(";")[0].strip()
                except Exception:
                    pass
        status = getattr(self.ui, "label_status", None)
        if status is not None:
            _theme_style(
                status,
                f"background: transparent; border: none; font-size: {px(dense.dash_font)}px; "
                f"font-weight: bold; color: {status_color}; {_status_font}",
            )
            status.setMinimumWidth(px(48 if dense.compact else 120))
            status.setMaximumWidth(px(280))
        pct = getattr(self, "label_pct", None)
        if pct is not None:
            _theme_style(
                pct,
                f"color: #ffffff; font-weight: bold; font-size: {px(max(9, dense.dash_font - 1))}px; {_status_font}",
            )
            pct.setFixedWidth(px(40))
        column = getattr(self, "_dash_dot_column", None)
        if column is not None:
            column.setFixedSize(px(40), px(24))
        cluster = getattr(self, "_dash_ready_cluster", None)
        if cluster is not None:
            cluster.setFixedHeight(px(24))
            cluster.layout().setSpacing(px(4))
        bar = getattr(self.ui, "progress_render", None)
        if isinstance(bar, AnimatedRenderBar):
            bar.set_interface_scale(scale)
        icon = getattr(self, "bottom_icon_label", None)
        if icon is not None:
            icon_sz = px(14 if dense.compact else 24)
            icon.setFixedSize(icon_sz, icon_sz)
        dot = getattr(self, "status_dot", None)
        if dot is not None:
            if (
                getattr(self, "_clips_scan_active", False)
                or getattr(self, "_rendered_scan_active", False)
            ) and hasattr(self, "_paint_status_dot_loading_wave"):
                self._paint_status_dot_loading_wave(
                    getattr(self, "_status_indicator_color", "#a871ff")
                )
            elif (
                getattr(self, "_update_check_busy", False)
                and not getattr(self, "_is_rendering", False)
                and hasattr(self, "_paint_status_dot_update_spin")
            ):
                self._paint_status_dot_update_spin(
                    getattr(self, "_status_indicator_color", "#a871ff")
                )
            elif (
                not getattr(self, "_is_rendering", False)
                and self._sync_dash_queue_status_chrome()
            ):
                pass
            elif dot.text().isdigit():
                self._paint_status_dot_queue_badge(int(dot.text()), status_color)
            else:
                self._paint_status_dot_plain(status_color)

        height, font, radius, pad = self._dash_button_metrics(dense)
        style_map = {
            "btn_start": getattr(self, "_dash_btn_style_start", None),
            "btn_pause": getattr(self, "_dash_btn_style_pause", None),
            "btn_cancel": getattr(self, "_dash_btn_style_cancel", None),
        }
        for btn_name, template in style_map.items():
            btn = getattr(self.ui, btn_name, None)
            if btn is None:
                continue
            btn.setMinimumSize(0, 0)
            btn.setFixedHeight(height)
            if template:
                _theme_style(
                    btn, self._fmt_dash_btn(template, font=font, radius=radius, pad=pad)
                )
        self._refresh_dash_secondary_button_styles(dense)
        settings_btn = getattr(self, "btn_render_settings", None)
        settings_style = getattr(self, "_dash_btn_style_render_settings", None)
        if settings_btn is not None and settings_style:
            settings_btn.setFixedHeight(height)
            _theme_style(
                settings_btn,
                self._fmt_dash_btn(settings_style, font=font, radius=radius, pad=pad),
            )
        if hasattr(self, "_sync_queue_scheme_chrome"):
            self._sync_queue_scheme_chrome()
        if hasattr(self, "_sync_dash_queue_status_chrome"):
            self._sync_dash_queue_status_chrome()
        if hasattr(self, "_pin_dash_queue_header_buttons"):
            self._pin_dash_queue_header_buttons()
        if scale_only:
            QTimer.singleShot(0, self._settle_portable_like_dash)
        elif hasattr(self, "apply_desktop_render_layout"):
            self.apply_desktop_render_layout()

    def apply_hidden_shell_splitter_handles(self) -> None:
        """Show or hide the Clips / player / queue handles from Settings."""
        from steempeg.ui.portable_splitter_reveal import apply_user_shell_handle_visibility

        apply_user_shell_handle_visibility(self)

    def _apply_startup_splitter_sizes(self):
        from steempeg.ui.layout_defaults import (
            DEFAULT_MAIN_SPLITTER_SIZES,
            DEFAULT_MAIN_SPLITTER_SIZES_COMPACT,
            STEAM_DECK_HEIGHT,
            STEAM_DECK_WIDTH,
            default_main_v_splitter_sizes,
            is_compact_layout,
            left_panel_min_width,
        )

        avail_w = self.ui.width() or STEAM_DECK_WIDTH
        avail_h = self.ui.height() or STEAM_DECK_HEIGHT
        compact = is_compact_layout(avail_w, widget=self.ui)
        default_main = (
            DEFAULT_MAIN_SPLITTER_SIZES_COMPACT if compact else DEFAULT_MAIN_SPLITTER_SIZES
        )
        # Prefer continuous left min when remembering is off / defaults.
        if not compact:
            default_main = [left_panel_min_width(avail_w, widget=self.ui), 100000]
        main_sizes = self.get_layout_setting("main_splitter_sizes", default_main)
        if hasattr(self.ui, "main_splitter"):
            self.ui.main_splitter.setSizes(main_sizes)
        self._apply_responsive_layout_mins()
        v_splitter = getattr(self, "main_v_splitter", None)
        if v_splitter is not None:
            portable_like = False
            if hasattr(self, "_desktop_render_layout_is_portable_like"):
                try:
                    portable_like = bool(self._desktop_render_layout_is_portable_like())
                except Exception:
                    portable_like = False
            if portable_like and hasattr(self, "_sync_portable_like_dock_chrome"):
                # Don't restore a tall neo dock height — glue dash height instead.
                self._sync_portable_like_dock_chrome()
            else:
                from steempeg.ui.layout_defaults import (
                    main_v_splitter_max_bottom,
                    scale_main_v_splitter_sizes,
                )

                default_v = default_main_v_splitter_sizes(
                    avail_w, avail_h, widget=self.ui
                )
                v_sizes = self.get_layout_setting("main_v_splitter_sizes", default_v)
                total = (
                    sum(v_splitter.sizes())
                    if sum(v_splitter.sizes()) > 0
                    else int(v_splitter.height() or avail_h or 0)
                )
                total = max(int(total), 1)
                # Prefer remembered proportions; fall back to tall defaults.
                if (
                    not v_sizes
                    or len(v_sizes) < 2
                    or int(v_sizes[1]) <= 80
                ):
                    v_sizes = default_v
                scaled = scale_main_v_splitter_sizes(
                    v_sizes, total, window_height=avail_h or total
                )
                # Extra guard: never cold-start at a near-dash stub height.
                max_bottom = main_v_splitter_max_bottom(avail_h or total)
                if scaled[1] < 200:
                    bottom = min(max(int(default_v[1]), 260), max_bottom)
                    bottom = min(bottom, max(total - 200, 1))
                    scaled = [total - bottom, bottom]
                v_splitter.setSizes(scaled)
        self.apply_hidden_shell_splitter_handles()
        # The handle pass can still run while the HWND is hidden. Pin Clips to
        # its minimum afterwards so the first maximize cannot grow a size-hint share.
        from steempeg.ui.portable_splitter_reveal import seed_startup_main_split

        seed_startup_main_split(self, int(self.ui.width() or 0))

    def _setup_custom_target_size(self):
        # --- UI INJECTION: STRICT CUSTOM TARGET SIZE ---
        if hasattr(self.ui, 'label_target_size'):
            from PySide6.QtWidgets import QWidget, QHBoxLayout, QLineEdit, QSizePolicy, QLabel, QToolTip
            from PySide6.QtGui import QIntValidator
            from PySide6.QtCore import QObject, QEvent

            self.size_container = QWidget()
            size_layout = QHBoxLayout(self.size_container)
            size_layout.setContentsMargins(0, 0, 0, 0)
            size_layout.setSpacing(6)

            self.ui.label_target_size.parentWidget().layout().replaceWidget(self.ui.label_target_size, self.size_container)
            self.ui.label_target_size.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)

            self.input_custom_size = QLineEdit()
            self.input_custom_size.setPlaceholderText("MB")
            self.input_custom_size.setFixedWidth(60)
            self.input_custom_size.setValidator(QIntValidator(1, 999999))
            self.input_custom_size.hide()
            self.input_custom_size.textChanged.connect(self.on_custom_size_changed)

            self.warn_size = QLabel()
            self.warn_size.setFixedSize(16, 16)
            from steempeg.ui.icon_assets import warning_pixmap
            _warn_pix = warning_pixmap(16)
            if not _warn_pix.isNull():
                self.warn_size.setPixmap(_warn_pix)
            self.warn_size.hide()

            class InstantTooltipFilter(QObject):
                def eventFilter(self, obj, event):
                    if event.type() == QEvent.Type.Enter:
                        QToolTip.showText(event.globalPosition().toPoint(), obj.toolTip(), obj)
                    elif event.type() == QEvent.Type.Leave:
                        QToolTip.hideText()
                    return False

            self.instant_tooltip = InstantTooltipFilter()
            self.warn_size.installEventFilter(self.instant_tooltip)

            size_layout.addWidget(self.ui.label_target_size)
            size_layout.addWidget(self.input_custom_size)
            size_layout.addWidget(self.warn_size)
            size_layout.addStretch()

            self.ui.label_target_size.setVisible(True)
            self.size_container.setVisible(False)
