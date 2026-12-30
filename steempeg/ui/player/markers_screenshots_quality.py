"""User markers, screenshots toast/actions, and preview quality / Linux remux rebinding."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import os
import re
import sys
import time
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QFrame, QHBoxLayout, QLabel, QMenu, QVBoxLayout, QWidget
from steempeg.infra.paths import get_save_directory
from steempeg.ui.message_dialog import steempeg_information


class _ScreenshotToastClickAwayFilter(QObject):
    """Dismiss the screenshot Tool toast on click-away / shell move / focus loss.

    The toast is a separate always-on-top-free ``Qt.Tool`` window (same family as
    the buffering pill), so it does not auto-close like ``Qt.Popup``. Filter
    clicks outside it and shell geometry/focus changes without eating the event.
    """

    def __init__(self, host):
        super().__init__(host.ui if getattr(host, "ui", None) is not None else None)
        self._host = host

    def eventFilter(self, obj, event):  # noqa: N802
        host = self._host
        toast = getattr(host, "_screenshot_toast", None)
        if toast is None:
            return False
        try:
            visible = toast.isVisible()
        except RuntimeError:
            return False
        if not visible:
            return False

        et = event.type()
        ui = getattr(host, "ui", None)

        if et == QEvent.Type.MouseButtonPress:
            if isinstance(obj, QWidget) and (obj is toast or toast.isAncestorOf(obj)):
                return False
            host._hide_screenshot_toast()
            return False

        if et == QEvent.Type.ApplicationDeactivate:
            host._hide_screenshot_toast()
            return False

        if et in (
            QEvent.Type.WindowDeactivate,
            QEvent.Type.Hide,
            QEvent.Type.Close,
            QEvent.Type.WindowStateChange,
        ):
            if ui is not None and obj is ui:
                host._hide_screenshot_toast()
            return False

        if et in (QEvent.Type.Move, QEvent.Type.Resize) and ui is not None and obj is ui:
            # Absolute-positioned Tool window; dragging/resizing leaves a ghost.
            host._hide_screenshot_toast()
            return False

        return False


class PlayerMarkersQualityMixin:
    """Mixin slice extracted from ``steempeg.ui.player.controller.PlayerMixin``."""

    def add_user_marker(self, target_ms=None):
        """ Sets a tag according to Gaben's GOST standard and saves it to JSON. """
        
        if not hasattr(self, 'custom_timeline'): return None
        canvas = self.custom_timeline.canvas
        
        markers_list = getattr(canvas, 'markers', None)
        if markers_list is None: return None

        # FIX: The "clicked" signal of QPushButton passes a boolean (False). 
        # We must ignore it so the marker doesn't fly to 0:00!
        if isinstance(target_ms, bool) or target_ms is None:
            current_time = int(canvas.visual_ms)
        else:
            current_time = int(target_ms)
            
        for m in markers_list:
            if m.get('time_ms', -1) == current_time:
                return None

        # Generate a powerful, unique ID
        new_id = str(int(time.time() * 1000))
        
        # 1. INTERNAL MARKER
        internal_marker = {
            'id': new_id,
            'time_ms': current_time,
            'raw_time_ms': current_time + getattr(canvas, 'current_offset_ms', 0),
            'icon_key': 'usermarker',
            'is_round': False,
            'title': '',
            'desc': '',
            'steempeg_owned': True,
        }
        markers_list.append(internal_marker)
        markers_list.sort(key=lambda x: x.get('time_ms', 0))
        if hasattr(canvas, "notify_markers_changed"):
            canvas.notify_markers_changed()
        else:
            canvas.update()
        
        rendered_path = getattr(canvas, "rendered_media_path", None)
        if rendered_path and os.path.isfile(rendered_path) and hasattr(self, "cache_dir"):
            from steempeg.core.rendered_media import canvas_markers_to_sidecar, save_markers_sidecar
            save_markers_sidecar(
                self.cache_dir,
                rendered_path,
                canvas_markers_to_sidecar(markers_list),
            )
            return internal_marker

        # 2. Persist: Steam timeline → app cache; missing Steam JSON → steempeg_timeline.json
        from steempeg.core.clip_markers_cache import (
            ensure_steempeg_timeline_json,
            is_steempeg_timeline_json,
            sync_user_markers_to_steempeg_timeline,
            upsert_user_marker,
        )

        clip_key = getattr(canvas, "current_clip_path", None) or getattr(
            self, "_preview_clip_path", None
        )
        if clip_key and not getattr(canvas, "current_clip_path", None):
            canvas.current_clip_path = clip_key

        json_path = getattr(canvas, "current_json_path", None)
        if clip_key and not is_steempeg_timeline_json(json_path):
            # No / non-steempeg timeline bound → create our file and use it.
            from steempeg.core.clip_markers_cache import is_steam_timeline_json

            if not is_steam_timeline_json(json_path):
                created = ensure_steempeg_timeline_json(
                    clip_key, cache_dir=getattr(self, "cache_dir", None)
                )
                if created:
                    json_path = created
                    canvas.current_json_path = created

        if is_steempeg_timeline_json(json_path):
            ok = sync_user_markers_to_steempeg_timeline(
                json_path,
                markers_list,
                offset_ms=int(getattr(canvas, "current_offset_ms", 0) or 0),
            )
            if not ok:
                logging.warning("Failed to persist user marker to %s", json_path)
            return internal_marker

        if hasattr(self, "cache_dir") and self.cache_dir:
            canvas._markers_cache_dir = self.cache_dir
            sniper = getattr(canvas, "sniper", None)
            if sniper is not None:
                sniper.cache_dir = self.cache_dir
            ok = upsert_user_marker(
                self.cache_dir,
                internal_marker,
                clip_path=clip_key,
                json_path=json_path,
            )
            if not ok:
                logging.warning("Failed to persist user marker to Steempeg cache")
            elif not clip_key:
                logging.warning(
                    "User marker saved under unknown identity — no clip folder bound"
                )
        else:
            logging.warning("No cache_dir — user marker not persisted")
        return internal_marker

    def duplicate_user_marker(self, marker, *, parent=None):
        """Clone a custom pin at +1s (nudge forward/back if that second is taken).

        Copies title / description / class / icon prefs onto the new instance.
        Returns the new marker dict, or None if nothing was created.
        """
        from steempeg.services import marker_prefs as mprefs
        from steempeg.ui.message_dialog import steempeg_information

        if not mprefs.is_user_marker(marker):
            return None
        if not hasattr(self, "custom_timeline"):
            return None
        canvas = self.custom_timeline.canvas
        markers_list = getattr(canvas, "markers", None)
        if markers_list is None:
            return None

        src_ms = int(marker.get("time_ms") or 0)
        preferred = src_ms + 1000
        duration_ms = int(getattr(canvas, "duration_ms", 0) or 0)
        target = mprefs.next_free_marker_time_ms(
            markers_list,
            preferred,
            duration_ms=duration_ms if duration_ms > 0 else None,
        )
        if target is None:
            host = parent or getattr(self, "ui", None)
            steempeg_information(
                host,
                "No free second",
                "Every second on this clip already has a marker — "
                "nothing left to duplicate into.",
            )
            return None

        before_ids = {str(m.get("id") or "") for m in markers_list}
        created = self.add_user_marker(target)
        new_marker = created
        if new_marker is None:
            for m in markers_list:
                mid = str(m.get("id") or "")
                if mid and mid not in before_ids:
                    new_marker = m
                    break
        if new_marker is None:
            return None

        src_key = mprefs.user_instance_prefs_key(
            marker.get("id"), time_ms=marker.get("time_ms")
        )
        ov = mprefs.marker_override(src_key)
        title = (
            str(marker.get("title") or "").strip()
            or str(ov.get("label") or "").strip()
        )
        desc = (
            str(marker.get("desc") or "").strip()
            or str(ov.get("description") or "").strip()
        )
        if title:
            new_marker["title"] = title
        if desc:
            new_marker["desc"] = desc

        new_key = mprefs.user_instance_prefs_key(
            new_marker.get("id"), time_ms=new_marker.get("time_ms")
        )
        if any(
            [
                ov.get("label"),
                ov.get("description"),
                ov.get("class_id"),
                ov.get("custom_icon"),
                ov.get("no_tint"),
            ]
        ) or title or desc:
            mprefs.set_marker_override(
                new_key,
                class_id=ov.get("class_id") or "",
                custom_icon=ov.get("custom_icon") or "",
                label=ov.get("label") or title or "",
                description=ov.get("description") or desc or "",
                no_tint=bool(ov.get("no_tint")),
            )

        try:
            from steempeg.core.clip_markers_cache import (
                is_steempeg_timeline_json,
                sync_user_markers_to_steempeg_timeline,
                update_user_marker_fields,
            )

            rendered_path = getattr(canvas, "rendered_media_path", None)
            if rendered_path and os.path.isfile(rendered_path) and hasattr(
                self, "cache_dir"
            ):
                from steempeg.core.rendered_media import (
                    canvas_markers_to_sidecar,
                    save_markers_sidecar,
                )

                save_markers_sidecar(
                    self.cache_dir,
                    rendered_path,
                    canvas_markers_to_sidecar(
                        [
                            m
                            for m in markers_list
                            if m.get("icon_key") == "usermarker"
                        ]
                    ),
                )
            else:
                json_path = getattr(canvas, "current_json_path", None)
                if is_steempeg_timeline_json(json_path):
                    sync_user_markers_to_steempeg_timeline(
                        json_path,
                        markers_list,
                        offset_ms=int(
                            getattr(canvas, "current_offset_ms", 0) or 0
                        ),
                    )
                else:
                    update_user_marker_fields(
                        getattr(self, "cache_dir", None)
                        or getattr(canvas, "_markers_cache_dir", None),
                        new_marker,
                        clip_path=getattr(canvas, "current_clip_path", None),
                        json_path=json_path,
                    )
        except Exception:
            logging.exception("Failed to persist duplicated marker fields")

        if hasattr(canvas, "invalidate_marker_prefs_cache"):
            canvas.invalidate_marker_prefs_cache()
        if hasattr(canvas, "notify_markers_changed"):
            canvas.notify_markers_changed()
        else:
            canvas.update()
        return new_marker

    def take_screenshot(self, target_ms=None):
        """ Takes a clean screenshot directly from MPV and saves it to the global folder. """
        if not hasattr(self, 'player') or not self.player: return
        
        # Ensure the global folder exists (just in case)
        try:
            from steempeg.ui.settings_prefs import resolve_screenshots_folder

            settings = {}
            if hasattr(self, "load_user_settings"):
                settings = self.load_user_settings() or {}
            self.screenshots_dir = resolve_screenshots_folder(settings)
        except Exception:
            if not hasattr(self, 'screenshots_dir') or not os.path.exists(self.screenshots_dir):
                self.screenshots_dir = os.path.join(get_save_directory(), "Screenshots")
                os.makedirs(self.screenshots_dir, exist_ok=True)
        if not os.path.isdir(self.screenshots_dir):
            os.makedirs(self.screenshots_dir, exist_ok=True)
            
        # Get the clip name (if selected) to add to the file name
        game_name = "Clip"
        clip_path = ""
        app_id = ""
        row = self.ui.table_clips.currentRow()
        if hasattr(self.ui, 'table_clips') and row >= 0:
            item = self.ui.table_clips.item(row, 0)
            if item:
                # Trim extra spaces from the ends of the name
                game_name = item.text().strip()
                # Replace characters forbidden in filenames with underscores.
                game_name = re.sub(r'[\\/*?:"<>|]', "_", game_name)
                clip_path = str(item.data(Qt.UserRole) or "").strip()
        if not clip_path:
            clip_path = str(getattr(self, "_preview_clip_path", None) or "").strip()
        if clip_path:
            from steempeg.core.rendered_media import parse_app_id_from_clip_folder

            app_id = parse_app_id_from_clip_folder(os.path.basename(clip_path)) or ""

        # Determine the time (if a marker was clicked, use its time; otherwise, use the player's time)
        pos_ms = (
            float(target_ms)
            if target_ms is not None
            else float(getattr(self.player, "time_pos", 0) or 0) * 1000.0
        )

        from steempeg.core.screenshot_clip_link import (
            build_steempeg_screenshot_filename,
            save_screenshot_clip_meta,
        )

        filename = build_steempeg_screenshot_filename(
            game_name, pos_ms, clip_path=clip_path
        )
        filepath = os.path.join(self.screenshots_dir, filename).replace('\\', '/')

        need_seek = False
        original_pos = getattr(self.player, 'time_pos', 0) or 0
        original_pos_ms = float(original_pos) * 1000

        # If we right-click far away from the slider, we need to jump there for a split second
        if target_ms is not None and abs(target_ms - original_pos_ms) > 200:
            need_seek = self._safe_mpv_seek(pos_ms / 1000.0)
            if need_seek:
                time.sleep(0.15)

        saved_ok = False
        try:
            self.player.command('screenshot-to-file', filepath, 'video')
            print(f"📸 Screenshot saved to: {filepath}")
            saved_ok = True
        except Exception as e:
            print(f"Screenshot error: {e}")

        # We jump back in as if nothing had happened.
        if need_seek:
            self._safe_mpv_seek(original_pos_ms / 1000.0)

        if saved_ok:
            if clip_path:
                save_screenshot_clip_meta(
                    filepath,
                    clip_path=clip_path,
                    app_id=app_id,
                    pos_ms=pos_ms,
                    game_name=game_name,
                )
            self._show_screenshot_toast(self.screenshots_dir, screenshot_path=filepath)

    def _steam_screenshot_marker_context(self, marker):
        """Resolve Steam user, app id, and screenshot folder for a timeline marker."""
        from steempeg.core.steam_screenshots import (
            resolve_steam_id_for_clip,
            steam_root_from_clip_path,
            steam_screenshots_dir,
            timeline_json_start_utc,
        )

        if not hasattr(self, "custom_timeline"):
            return None
        canvas = self.custom_timeline.canvas
        clip_path = getattr(canvas, "current_clip_path", None) or getattr(
            self, "_preview_clip_path", None
        )
        app_id = getattr(canvas, "current_app_id", None)
        if not clip_path or not app_id:
            steempeg_information(
                self.ui,
                "Screenshot",
                "Open a Steam Game Recording clip first — screenshot lookup needs the clip folder.",
            )
            return None

        steam_id = resolve_steam_id_for_clip(
            clip_path, getattr(self, "clips_folders", None) or []
        )
        if not steam_id:
            steempeg_information(
                self.ui,
                "Screenshot",
                "Could not determine your Steam user id from the library folder path.",
            )
            return None

        marker_ms = float(marker.get("time_ms", 0))
        raw_time_ms = marker.get("raw_time_ms")
        if raw_time_ms is None:
            raw_time_ms = marker_ms + float(getattr(canvas, "current_offset_ms", 0) or 0)
        else:
            raw_time_ms = float(raw_time_ms)

        json_path = getattr(canvas, "current_json_path", None)
        json_start_utc = getattr(canvas, "current_json_start_utc", None)
        if json_start_utc is None:
            json_start_utc = timeline_json_start_utc(json_path)
        timeline_id = (
            os.path.splitext(os.path.basename(json_path))[0]
            if json_path
            else None
        )
        steam_path = steam_root_from_clip_path(clip_path)

        return {
            "clip_path": clip_path,
            "steam_id": steam_id,
            "steam_path": steam_path,
            "timeline_id": timeline_id,
            "app_id": str(app_id),
            "marker_ms": marker_ms,
            "raw_time_ms": raw_time_ms,
            "json_start_utc": json_start_utc,
            "folder": steam_screenshots_dir(steam_id, str(app_id), steam_path=steam_path),
        }

    def open_steam_screenshot_for_marker(self, marker):
        """Open the Steam client screenshot that matches a timeline screenshot marker."""
        from steempeg.core.steam_screenshots import (
            expected_screenshot_hints,
            find_steam_screenshot_files,
        )

        ctx = self._steam_screenshot_marker_context(marker)
        if not ctx:
            return

        files = find_steam_screenshot_files(
            steam_id=ctx["steam_id"],
            app_id=ctx["app_id"],
            json_start_utc=ctx["json_start_utc"],
            raw_time_ms=ctx["raw_time_ms"],
            clip_path=ctx["clip_path"],
            marker_time_ms=ctx["marker_ms"],
            steam_path=ctx["steam_path"],
            timeline_id=ctx["timeline_id"],
        )
        if not files:
            hints = expected_screenshot_hints(
                json_start_utc=ctx["json_start_utc"],
                raw_time_ms=ctx["raw_time_ms"],
                clip_path=ctx["clip_path"],
                marker_time_ms=ctx["marker_ms"],
            )
            hint_line = (
                f"Expected around: {', '.join(hints)} (local date/time when captured)."
                if hints
                else "Steam names files as YYYYMMDDHHMMSS_1.jpg (local date/time when captured)."
            )
            steempeg_information(
                self.ui,
                "Screenshot",
                "No matching Steam screenshot was found on disk.\n\n"
                f"Looked in:\n{ctx['folder']}\n\n"
                f"{hint_line}",
            )
            return

        if len(files) == 1:
            self._open_file_with_default_app(files[0])
            return

        pick = QMenu(self.ui)
        from steempeg.ui import ui_theme as ut

        pick.setStyleSheet(ut.compact_menu_stylesheet())
        for path in files:
            action = pick.addAction(os.path.basename(path))
            action.triggered.connect(
                lambda _checked=False, p=path: self._open_file_with_default_app(p)
            )
        pick.exec(QCursor.pos())

    def open_marker_settings_for_marker(self, marker):
        """Open Marker Settings modeless and select this timeline pin (stock or custom)."""
        from steempeg.ui.marker_settings_dialog import show_marker_settings_dialog

        show_marker_settings_dialog(self, select_marker=marker)

    def open_steam_screenshot_folder_for_marker(self, marker):
        """Open the Steam screenshots folder with the matching screenshot selected."""
        from steempeg.core.steam_screenshots import find_steam_screenshot_files
        from steempeg.infra.paths import open_in_file_manager, reveal_in_file_manager

        ctx = self._steam_screenshot_marker_context(marker)
        if not ctx:
            return

        files = find_steam_screenshot_files(
            steam_id=ctx["steam_id"],
            app_id=ctx["app_id"],
            json_start_utc=ctx["json_start_utc"],
            raw_time_ms=ctx["raw_time_ms"],
            clip_path=ctx["clip_path"],
            marker_time_ms=ctx["marker_ms"],
            steam_path=ctx["steam_path"],
            timeline_id=ctx["timeline_id"],
        )
        if not files:
            folder = ctx["folder"]
            if os.path.isdir(folder):
                open_in_file_manager(folder)
            else:
                steempeg_information(
                    self.ui,
                    "Screenshot folder",
                    "Steam screenshot folder was not found on disk.\n\n"
                    f"Expected:\n{folder}",
                )
            return

        if len(files) == 1:
            reveal_in_file_manager(files[0])
            return

        pick = QMenu(self.ui)
        from steempeg.ui import ui_theme as ut

        pick.setStyleSheet(ut.compact_menu_stylesheet())
        for path in files:
            action = pick.addAction(os.path.basename(path))
            action.triggered.connect(
                lambda _checked=False, p=path: reveal_in_file_manager(p)
            )
        pick.exec(QCursor.pos())

    @staticmethod
    def _open_file_with_default_app(path: str) -> None:
        from steempeg.infra.paths import open_path_with_default_app

        if not path:
            return
        abs_path = os.path.abspath(path)
        try:
            # Linux: subprocess helpers with restored session env — not
            # QDesktopServices.openUrl(), which often returns True without opening
            # when DBus/XDG_RUNTIME_DIR are missing (Steam launch, Bazzite/KDE).
            open_path_with_default_app(abs_path)
        except OSError as exc:
            logging.error("Failed to open file %s: %s", abs_path, exc)

    def _hide_screenshot_toast(self) -> None:
        """Hide the screenshot toast and drop its click-away filter."""
        timer = getattr(self, "_screenshot_toast_timer", None)
        if timer is not None:
            timer.stop()
        toast = getattr(self, "_screenshot_toast", None)
        if toast is not None:
            try:
                toast.hide()
            except RuntimeError:
                pass
        self._uninstall_screenshot_toast_clickaway()

    def _install_screenshot_toast_clickaway(self) -> None:
        if getattr(self, "_screenshot_toast_clickaway_installed", False):
            return
        app = QApplication.instance()
        if app is None:
            return
        filt = getattr(self, "_screenshot_toast_clickaway", None)
        if filt is None:
            filt = _ScreenshotToastClickAwayFilter(self)
            self._screenshot_toast_clickaway = filt
        from steempeg.ui.app_events import install_app_filter

        install_app_filter(
            app,
            filt,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.ApplicationDeactivate,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.Hide,
            QEvent.Type.Close,
            QEvent.Type.WindowStateChange,
            QEvent.Type.Move,
            QEvent.Type.Resize,
        )
        ui = getattr(self, "ui", None)
        if ui is not None:
            ui.installEventFilter(filt)
        self._screenshot_toast_clickaway_installed = True

    def _uninstall_screenshot_toast_clickaway(self) -> None:
        if not getattr(self, "_screenshot_toast_clickaway_installed", False):
            return
        filt = getattr(self, "_screenshot_toast_clickaway", None)
        app = QApplication.instance()
        if filt is not None:
            if app is not None:
                from steempeg.ui.app_events import remove_app_filter

                remove_app_filter(app, filt)
            ui = getattr(self, "ui", None)
            if ui is not None:
                try:
                    ui.removeEventFilter(filt)
                except RuntimeError:
                    pass
        self._screenshot_toast_clickaway_installed = False

    def _apply_screenshot_toast_theme(self) -> None:
        """Style the screenshot toast to match Panel layout and the active palette."""
        panel = getattr(self, "_screenshot_toast_panel", None)
        if panel is None:
            return
        from PySide6.QtGui import QFont

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.pro_appearance import set_accent_stylesheet

        p = ut.active_palette()
        panel.setStyleSheet(
            tok.with_tooltip_style(
                f"QFrame#screenshotToast {{ background-color: {p.bg_elevated};"
                f" border: 1px solid {p.border_card}; border-radius: 16px;"
                f" font-family: {tok.FONT_APP}; }}"
                f" QLabel#screenshotToastTitle {{ color: #ffffff; background: transparent;"
                f" border: none; }}"
                f" QLabel#screenshotToastLabel {{ color: {tok.TEXT_MUTED}; background: transparent;"
                f" border: none; }}"
            )
        )
        icon_badge = getattr(self, "_screenshot_toast_icon", None)
        if icon_badge is not None:
            icon_badge.setStyleSheet(
                f"QLabel#screenshotToastIcon {{ background-color: {p.button_secondary_bg};"
                f" border: 1px solid {p.button_secondary_border}; border-radius: 10px; }}"
            )
        title_label = getattr(self, "_screenshot_toast_title", None)
        if title_label is not None:
            title_label.setFont(tok.ui_qfont(pixel_size=13, weight=QFont.Weight.Bold))
        path_label = getattr(self, "_screenshot_toast_label", None)
        if path_label is not None:
            path_label.setFont(tok.ui_qfont(pixel_size=11))

        secondary = (
            ut.dash_secondary_button_stylesheet(font=13, radius=16, pad="4px 12px")
            + " QPushButton:focus:enabled { border-color: #b29ae7; }"
        )
        accent_done = (
            secondary
            + " QPushButton { background-color: rgba(178, 154, 231, 58);"
            + " border-color: #8e7cc3; }"
            + " QPushButton:hover { background-color: rgba(178, 154, 231, 72);"
            + " border-color: #b29ae7; }"
            + " QPushButton:pressed { background-color: rgba(178, 154, 231, 37); }"
        )
        btn_font = tok.ui_qfont(pixel_size=13, weight=QFont.Weight.Bold)
        copy_btn = getattr(self, "_screenshot_toast_btn", None)
        if copy_btn is not None:
            copy_btn.setFont(btn_font)
            set_accent_stylesheet(copy_btn, secondary)
        open_btn = getattr(self, "_screenshot_toast_open_btn", None)
        if open_btn is not None:
            open_btn.setFont(btn_font)
            set_accent_stylesheet(open_btn, accent_done)

    def _show_screenshot_toast(self, directory, *, screenshot_path=None):
        """Flash a modern 'Screenshot saved' toast with copy/open actions."""
        if self._main_shell_is_minimized():
            return
        from PySide6.QtCore import QSize
        from PySide6.QtGui import QFontMetrics

        from steempeg.ui.icon_assets import folder_icon, tinted_icon, tinted_pixmap
        from steempeg.ui.widgets.chrome_buttons import AlignedIconTextButton

        directory = os.path.normpath(directory)

        toast = getattr(self, "_screenshot_toast", None)
        if toast is None:
            toast = QWidget(self.ui)
            toast.setObjectName("screenshotToastHost")
            # Tool (not ToolTip) without stays-on-top — stays under Clips Manager sheets.
            # Not Qt.Popup: we keep WA_ShowWithoutActivating so copy/open don't steal focus;
            # click-away is handled by _ScreenshotToastClickAwayFilter instead.
            toast.setWindowFlags(
                Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
            )
            toast.setAttribute(Qt.WA_ShowWithoutActivating, True)
            toast.setAttribute(Qt.WA_TranslucentBackground, True)

            shell = QVBoxLayout(toast)
            shell.setContentsMargins(0, 0, 0, 0)

            panel = QFrame(toast)
            panel.setObjectName("screenshotToast")
            row = QHBoxLayout(panel)
            row.setContentsMargins(14, 10, 12, 10)
            row.setSpacing(10)

            icon_badge = QLabel(panel)
            icon_badge.setObjectName("screenshotToastIcon")
            icon_badge.setFixedSize(28, 28)
            icon_badge.setAlignment(Qt.AlignmentFlag.AlignCenter)
            cam_pix = tinted_pixmap("camera.png", "#e8e8ec", 15, dpr=2.0)
            if not cam_pix.isNull():
                icon_badge.setPixmap(cam_pix)
            row.addWidget(icon_badge, 0, Qt.AlignmentFlag.AlignVCenter)

            text_col = QVBoxLayout()
            text_col.setContentsMargins(0, 0, 0, 0)
            text_col.setSpacing(1)

            title_label = QLabel("Screenshot saved", panel)
            title_label.setObjectName("screenshotToastTitle")
            text_col.addWidget(title_label)

            label = QLabel(panel)
            label.setObjectName("screenshotToastLabel")
            text_col.addWidget(label)
            row.addLayout(text_col)
            row.addSpacing(4)

            copy_btn = AlignedIconTextButton("Copy path", panel, horizontal_pad=28)
            copy_btn.setFixedHeight(32)
            copy_btn.setIcon(tinted_icon("copyfile.png", "#e8e8ec", 13))
            copy_btn.setIconSize(QSize(13, 13))
            copy_btn.setCursor(Qt.PointingHandCursor)
            copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            row.addWidget(copy_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            open_btn = AlignedIconTextButton("Open folder", panel, horizontal_pad=28)
            open_btn.setFixedHeight(32)
            open_btn.setIcon(folder_icon(13, "#f2f2f4"))
            open_btn.setIconSize(QSize(13, 13))
            open_btn.setCursor(Qt.PointingHandCursor)
            open_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            row.addWidget(open_btn, 0, Qt.AlignmentFlag.AlignVCenter)

            shell.addWidget(panel)

            self._screenshot_toast = toast
            self._screenshot_toast_panel = panel
            self._screenshot_toast_icon = icon_badge
            self._screenshot_toast_title = title_label
            self._screenshot_toast_label = label
            self._screenshot_toast_btn = copy_btn
            self._screenshot_toast_open_btn = open_btn
            self._screenshot_toast_timer = QTimer(toast)
            self._screenshot_toast_timer.setSingleShot(True)
            self._screenshot_toast_timer.timeout.connect(self._hide_screenshot_toast)
            copy_btn.clicked.connect(self._copy_screenshot_dir)
            open_btn.clicked.connect(self._open_screenshot_dir)

        self._apply_screenshot_toast_theme()

        self._screenshot_toast_dir = directory
        self._screenshot_toast_file = (
            screenshot_path
            if screenshot_path and os.path.isfile(screenshot_path)
            else None
        )
        fm = QFontMetrics(self._screenshot_toast_label.font())
        elided_dir = fm.elidedText(directory, Qt.TextElideMode.ElideMiddle, 260)
        self._screenshot_toast_label.setText(elided_dir)
        self._screenshot_toast_label.setToolTip(directory)
        if hasattr(self, "_screenshot_toast_btn"):
            self._screenshot_toast_btn.setText("Copy path")
            self._screenshot_toast_btn.setIcon(
                tinted_icon("copyfile.png", "#e8e8ec", 13)
            )
            self._screenshot_toast_btn.setIconSize(QSize(13, 13))

        toast = self._screenshot_toast
        toast.adjustSize()
        if sys.platform == "win32":
            try:
                from steempeg.infra.window_focus import detach_tool_ownership

                detach_tool_ownership(toast)
            except Exception:
                pass

        # Anchor just above the camera button so it never spills off the bottom edge.
        anchor = getattr(self, "btn_screenshot", None) or self.ui
        try:
            top_left = anchor.mapToGlobal(anchor.rect().topLeft())
            x = top_left.x() + anchor.width() - toast.width()
            y = top_left.y() - toast.height() - 8
        except Exception:
            geo = self.ui.geometry()
            x = geo.x() + (geo.width() - toast.width()) // 2
            y = geo.y() + geo.height() - toast.height() - 40
        toast.move(max(0, x), max(0, y))
        # Do not raise_() — owned/transient Tools re-stack the Steempeg shell over
        # Explorer. Show without activating; ownership already detached above.
        toast.setAttribute(Qt.WA_ShowWithoutActivating, True)
        if sys.platform == "win32":
            try:
                import ctypes

                toast.createWinId()
                hwnd = int(toast.winId())
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 4)  # SW_SHOWNOACTIVATE
                    if not toast.isVisible():
                        toast.setVisible(True)
                else:
                    toast.show()
            except Exception:
                toast.show()
        else:
            toast.show()
        self._install_screenshot_toast_clickaway()
        self._screenshot_toast_timer.start(5000)

    def _copy_screenshot_dir(self):
        directory = getattr(self, "_screenshot_toast_dir", None)
        if not directory:
            return
        QApplication.clipboard().setText(directory)
        if hasattr(self, "_screenshot_toast_btn"):
            from PySide6.QtCore import QSize

            from steempeg.ui.icon_assets import completed_badge_icon

            self._screenshot_toast_btn.setText("Copied")
            self._screenshot_toast_btn.setIcon(completed_badge_icon("#4cd964", 13))
            self._screenshot_toast_btn.setIconSize(QSize(13, 13))

    def _open_screenshot_dir(self):
        from steempeg.infra.paths import open_in_file_manager, reveal_in_file_manager

        directory = getattr(self, '_screenshot_toast_dir', None)
        screenshot_path = getattr(self, '_screenshot_toast_file', None)
        if screenshot_path and os.path.isfile(screenshot_path):
            reveal_in_file_manager(screenshot_path)
            return
        if directory and os.path.isdir(directory):
            open_in_file_manager(directory)
            return
        logging.error("Failed to open screenshots folder: %s", directory)

    def _init_preview_quality(self) -> None:
        from steempeg.ui.player import preview_quality as pq

        saved = self.load_user_settings().get(pq.SETTINGS_KEY, pq.DEFAULT_QUALITY)
        self._preview_quality_id = pq.normalize_quality_id(saved)

    def _apply_saved_preview_quality_to_player(
        self, retry: int = 0, *, switch_gen: int | None = None
    ) -> None:
        if switch_gen is None:
            switch_gen = getattr(self, "_media_switch_gen", 0)
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            return
        from steempeg.ui.player import preview_quality as pq

        if (getattr(self, "_is_switching", False)
                or getattr(self, "_awaiting_first_frame", False)):
            QTimer.singleShot(
                60, lambda g=switch_gen: self._apply_saved_preview_quality_to_player(retry, switch_gen=g)
            )
            return

        preset_id = pq.normalize_quality_id(getattr(self, "_preview_quality_id", pq.DEFAULT_QUALITY))
        player = getattr(self, "player", None)
        if preset_id == pq.DEFAULT_QUALITY:
            pq.apply_mpv_preview_quality(player, preset_id)
            return
        if not player:
            return
        ok = pq.apply_mpv_preview_quality(player, preset_id)
        if ok:
            return
        # Height unknown / filter not ready yet — retry, do not wipe the setting.
        if retry < 25:
            QTimer.singleShot(
                100,
                lambda g=switch_gen: self._apply_saved_preview_quality_to_player(retry + 1, switch_gen=g),
            )

    def set_preview_quality(self, preset_id: str, *, persist: bool = True) -> None:
        from steempeg.ui.player import preview_quality as pq

        preset_id = pq.normalize_quality_id(preset_id)
        # Always re-apply from true decode height (cached), never from post-vf size.
        self._preview_quality_id = preset_id
        # Product path (Windows + Linux native DASH): live MPV vf, no file reload.
        ok = pq.apply_mpv_preview_quality(getattr(self, "player", None), preset_id)
        if not ok and preset_id != pq.DEFAULT_QUALITY:
            # Defer once playback/dec-params settle — keep menu selection.
            QTimer.singleShot(120, lambda p=preset_id: self._retry_preview_quality(p))
        if persist:
            self.save_user_settings(pq.SETTINGS_KEY, preset_id)
        # Remux-keyed mkv switch only when this open still requires the bridge
        # (force remux / missing demux / experimental auto heights).
        if self._linux_preview_needs_remux_rebind(preset_id):
            self._maybe_rebind_linux_remux_preview_quality(preset_id)

    def _linux_preview_needs_remux_rebind(self, preset_id: str) -> bool:
        """True when gear must rebuild a quality-keyed remux instead of live vf."""
        if sys.platform == "win32":
            return False
        try:
            from steempeg.core.dash.mpd_playback import should_remux_mpd_for_playback

            if not should_remux_mpd_for_playback(preset_id):
                return False
        except Exception:
            return False
        return self._playing_linux_dash_remux()

    def _playing_linux_dash_remux(self) -> bool:
        """True when the open clip is a Linux remux of a Steam ``.mpd`` (not live mpd)."""
        if sys.platform == "win32":
            return False
        if hasattr(self, "_is_previewing_rendered_media") and self._is_previewing_rendered_media():
            return False
        mpd = getattr(self, "_current_mpd_abs_path", None) or ""
        if not (mpd and str(mpd).lower().endswith(".mpd")):
            return False
        play = getattr(self, "_current_play_abs_path", None) or ""
        # Native live DASH: libmpv opened the .mpd directly.
        if play and str(play).lower().endswith(".mpd"):
            return False
        from steempeg.core.dash.mpd_playback import host_libmpv_needs_mpd_bridge

        if not host_libmpv_needs_mpd_bridge():
            return False
        # Remux cache / growing tmp derived from the mpd.
        return bool(play) and os.path.normcase(os.path.normpath(play)) != os.path.normcase(
            os.path.normpath(mpd)
        )

    def _arm_remux_quality_hold(self, seek_sec: float, *, message: str | None = None) -> None:
        """Freeze timeline + Buffering overlay while a Linux remux quality switch runs."""
        seek_sec = max(0.0, float(seek_sec or 0.0))
        self._remux_quality_hold_active = True
        self._remux_quality_hold_seek = seek_sec
        self._remux_quality_hold_message = message or "Preparing…"
        self._remux_quality_hold_token = int(getattr(self, "_remux_quality_hold_token", 0) or 0) + 1
        hold_token = self._remux_quality_hold_token
        # Pin stick without emitting seek_requested (would yank the still-open file).
        timeline = getattr(self, "custom_timeline", None)
        canvas = getattr(timeline, "canvas", None) if timeline is not None else None
        if canvas is not None and float(getattr(canvas, "duration_ms", 0) or 0) > 0:
            ms = min(seek_sec * 1000.0, float(canvas.duration_ms))
            canvas.visual_ms = ms
            canvas.target_ms = ms
            canvas.is_playing = False
            canvas.vlc_last_update_time = time.time()
            # Block set_vlc_time / interpolation from fighting the pin.
            canvas.user_seek_lock_time = time.time() + 180.0
            try:
                canvas.update()
            except Exception:
                pass
            if hasattr(self.ui, "label_time"):
                dur_ms = int(float(canvas.duration_ms))
                def _fmt(ms_v: int) -> str:
                    s = max(0, ms_v) // 1000
                    return f"{(s % 3600) // 60:02d}:{s % 60:02d}"
                self.ui.label_time.setText(f"{_fmt(int(ms))} / {_fmt(dur_ms)}")
        try:
            if hasattr(self, "player") and self.player:
                self.player.pause = True
        except Exception:
            pass
        self._set_playback_loading(True, self._remux_quality_hold_message)
        # Hard safety: never leave Preparing/Buffering owned by a remux hold forever.
        QTimer.singleShot(
            180_000,
            lambda t=hold_token: self._remux_quality_hold_watchdog(t),
        )

    def _remux_quality_hold_watchdog(self, token: int) -> None:
        """Drop a stuck remux-quality overlay if seek restore never finishes."""
        if token != getattr(self, "_remux_quality_hold_token", 0):
            return
        if not getattr(self, "_remux_quality_hold_active", False):
            return
        logging.warning("Remux quality hold watchdog: clearing stuck Preparing/Buffering overlay")
        self._clear_remux_quality_hold()
        try:
            if hasattr(self, "player") and self.player:
                self.player.pause = False
        except Exception:
            pass

    def _clear_remux_quality_hold(self) -> None:
        """Release timeline pin / overlay owned by a remux quality switch."""
        was = bool(getattr(self, "_remux_quality_hold_active", False))
        self._remux_quality_hold_active = False
        self._remux_quality_hold_seek = None
        self._remux_quality_hold_message = None
        timeline = getattr(self, "custom_timeline", None)
        canvas = getattr(timeline, "canvas", None) if timeline is not None else None
        if canvas is not None:
            # Drop the long lock so normal sync resumes.
            canvas.user_seek_lock_time = 0.0
        if was:
            self._set_playback_loading(False)

    def _capture_preview_seek_sec(self) -> float:
        """Best current playhead for quality-switch restore (mpv, else timeline)."""
        seek_pos = 0.0
        try:
            seek_pos = float(getattr(self.player, "time_pos", 0) or 0)
        except Exception:
            seek_pos = 0.0
        timeline = getattr(self, "custom_timeline", None)
        canvas = getattr(timeline, "canvas", None) if timeline is not None else None
        if canvas is not None:
            try:
                visual_sec = float(getattr(canvas, "visual_ms", 0) or 0) / 1000.0
            except Exception:
                visual_sec = 0.0
            # Prefer timeline when mpv already reset / lagging after a prior reopen.
            if visual_sec > seek_pos + 0.35 or seek_pos < 0.25:
                seek_pos = max(seek_pos, visual_sec)
        return max(0.0, seek_pos)

    @staticmethod
    def _norm_media_path(path: str | None) -> str:
        if not path:
            return ""
        return os.path.normcase(os.path.normpath(str(path).replace("\\", "/")))

    def _mpv_path_matches_play_abs(self) -> bool:
        """True when libmpv's open path is the remux/play target (not the prior clip)."""
        want = self._norm_media_path(getattr(self, "_current_play_abs_path", None))
        if not want:
            return False
        player = getattr(self, "player", None)
        if not player:
            return False
        try:
            player_path = getattr(player, "path", None)
            if player_path and player_path == getattr(self, "_current_clip_playback_url", None):
                return True
            have = self._norm_media_path(player_path)
        except Exception:
            return False
        return bool(have) and have == want

    def _schedule_remux_seek_restore(
        self,
        seek_sec: float,
        switch_gen: int,
        attempts: int = 0,
        *,
        path_ready: bool = False,
        seek_issued: bool = False,
    ) -> None:
        """Retry absolute seek after remux reopen until PTS is near the prior playhead.

        Must not trust ``time_pos`` until mpv's path matches the new play file —
        otherwise a stale position from the previous quality falsely "lands" the
        restore (attempts=0) and clears Preparing into eternal Buffering.
        """
        if switch_gen != getattr(self, "_media_switch_gen", 0):
            self._clear_remux_quality_hold()
            return
        seek_sec = float(seek_sec)
        if seek_sec <= 0.05:
            self._clear_remux_quality_hold()
            try:
                if hasattr(self, "player") and self.player:
                    self.player.pause = False
            except Exception:
                pass
            return

        def _retry(*, ready: bool = path_ready, issued: bool = seek_issued, delay: int = 50) -> None:
            QTimer.singleShot(
                delay,
                lambda: self._schedule_remux_seek_restore(
                    seek_sec,
                    switch_gen,
                    attempts + 1,
                    path_ready=ready,
                    seek_issued=issued,
                ),
            )

        if not self._mpv_has_media():
            if attempts < 160:
                _retry(ready=False, issued=False, delay=50)
            else:
                logging.warning(
                    "Remux quality seek restore abandoned (player not ready, want=%.2fs)",
                    seek_sec,
                )
                self._clear_remux_quality_hold()
                try:
                    if hasattr(self, "player") and self.player:
                        self.player.pause = False
                except Exception:
                    pass
            return

        # Wait until the *new* remux/cache path is actually open.
        if not self._mpv_path_matches_play_abs():
            if attempts < 200:
                _retry(ready=False, issued=False, delay=50)
            else:
                logging.warning(
                    "Remux quality seek restore abandoned (path mismatch, want=%.2fs path=%s)",
                    seek_sec,
                    getattr(self, "_current_play_abs_path", None),
                )
                self._clear_remux_quality_hold()
                try:
                    if hasattr(self, "player") and self.player:
                        self.player.pause = False
                except Exception:
                    pass
            return

        if not path_ready:
            # First tick with the new path loaded — ignore any leftover time_pos.
            _retry(ready=True, issued=False, delay=40)
            return

        remux = getattr(self, "_progressive_remux", None)
        remux_inflight = False
        if remux is not None:
            try:
                remux_inflight = remux[1].poll() is None
            except Exception:
                remux_inflight = False

        dur = self._playback_duration_sec() or 0.0
        # Incomplete growing files report a short duration — keep waiting.
        if dur > 0.5 and seek_sec > dur + 1.0 and remux_inflight:
            if attempts < 600:
                _retry(ready=True, issued=seek_issued, delay=100)
                return

        target = seek_sec
        if dur > 0.5:
            target = min(seek_sec, max(0.0, float(dur) - 0.05))

        # Bypass _safe_mpv_seek gates — quality rebind may still be settling first-frame.
        issued = False
        try:
            if self._mpv_has_media() and self._mpv_path_matches_play_abs():
                self.player.seek(float(target), reference="absolute", precision="exact")
                issued = True
        except Exception:
            try:
                self.player.time_pos = float(target)
                issued = True
            except Exception:
                issued = False

        if issued:
            seek_issued = True

        try:
            pos = float(getattr(self.player, "time_pos", 0) or 0)
        except Exception:
            pos = 0.0

        # Require at least one seek into the new file before accepting a land —
        # never treat the previous clip's time_pos as success.
        if (not seek_issued) or abs(pos - target) > 1.25:
            max_attempts = 600 if remux_inflight else 200
            if attempts < max_attempts:
                _retry(ready=True, issued=seek_issued, delay=50 if issued else 80)
                return
            logging.warning(
                "Remux quality seek restore gave up (want=%.2fs got=%.2fs)",
                target,
                pos,
            )

        landed = pos if seek_issued and abs(pos - target) <= 1.25 else target
        logging.info(
            "Remux quality seek restore %.2fs (got=%.2fs, attempts=%d)",
            target,
            pos,
            attempts,
        )
        timeline = getattr(self, "custom_timeline", None)
        canvas = getattr(timeline, "canvas", None) if timeline is not None else None
        if canvas is not None and float(getattr(canvas, "duration_ms", 0) or 0) > 0:
            ms = landed * 1000.0
            canvas.user_seek_lock_time = 0.0
            canvas.visual_ms = ms
            canvas.target_ms = ms
            canvas.vlc_last_update_time = time.time()
            try:
                canvas.update()
            except Exception:
                pass
        self._ignore_playback_stall(0.8)
        self._clear_remux_quality_hold()
        try:
            if hasattr(self, "player") and self.player:
                self.player.pause = False
        except Exception:
            pass

    def _maybe_rebind_linux_remux_preview_quality(self, preset_id: str) -> None:
        """Rebuild / switch remux cache when the player gear changes on Linux."""
        if not self._playing_linux_dash_remux():
            return
        from steempeg.core.dash.mpd_playback import (
            existing_playback_cache_for_play,
            max_height_for_quality,
            normalize_remux_quality_id,
            should_remux_mpd_for_playback,
        )

        qid = normalize_remux_quality_id(preset_id)
        cur_qid = getattr(self, "_current_remux_quality_id", None)
        want_remux = should_remux_mpd_for_playback(qid)
        # Native Source (auto + demux): cur_qid is None.
        if not want_remux and cur_qid is None:
            return
        if want_remux and cur_qid == qid:
            return

        mpd = os.path.abspath(self._current_mpd_abs_path).replace("\\", "/")
        clip_path = getattr(self, "_preview_clip_path", None) or mpd
        max_h = max_height_for_quality(qid)
        switch_gen = getattr(self, "_media_switch_gen", 0)
        seek_pos = self._capture_preview_seek_sec()
        hold_msg = "Buffering…" if qid == "source" else f"Preparing {qid}…"
        self._arm_remux_quality_hold(seek_pos, message=hold_msg)

        # Experimental auto: Source with demux → play the .mpd directly.
        if not want_remux:
            logging.info(
                "Preview quality source: native DASH %s (seek=%.2fs)",
                mpd,
                seek_pos,
            )
            self._current_remux_quality_id = None
            self._start_clip_playback(
                switch_gen,
                mpd,
                mpd,
                clip_path,
                seek_after=seek_pos,
            )
            return

        cached = existing_playback_cache_for_play(mpd, quality_id=qid)
        if cached:
            logging.info(
                "Preview quality %s: switching remux cache %s (seek=%.2fs)",
                qid,
                cached,
                seek_pos,
            )
            self._current_remux_quality_id = qid
            self._start_clip_playback(
                switch_gen,
                mpd,
                cached.replace("\\", "/"),
                clip_path,
                seek_after=seek_pos,
            )
            return

        logging.info(
            "Preview quality %s: remuxing DASH at %s (seek=%.2fs)",
            qid,
            f"{max_h}p" if max_h else "source",
            seek_pos,
        )
        # Claim the quality immediately so a second gear click does not fork jobs.
        self._current_remux_quality_id = qid
        self._start_clip_remux_async(
            switch_gen,
            mpd,
            clip_path,
            quality_id=qid,
            max_height=max_h,
            seek_after=seek_pos,
        )

    def _retry_preview_quality(self, preset_id: str, retry: int = 0) -> None:
        from steempeg.ui.player import preview_quality as pq

        if pq.normalize_quality_id(getattr(self, "_preview_quality_id", "")) != preset_id:
            return
        if pq.apply_mpv_preview_quality(getattr(self, "player", None), preset_id):
            return
        if retry < 15:
            QTimer.singleShot(100, lambda: self._retry_preview_quality(preset_id, retry + 1))

    def show_preview_quality_menu(self) -> None:
        if hasattr(self, "_is_previewing_rendered_media") and self._is_previewing_rendered_media():
            return
        from PySide6.QtGui import QActionGroup
        from PySide6.QtWidgets import QMenu

        from steempeg.ui import ui_theme as ut
        from steempeg.ui.player import preview_quality as pq

        menu = QMenu(self.ui)
        ut.set_stylesheet_if_changed(menu, pq.menu_stylesheet())

        title = menu.addAction("Preview quality")
        title.setEnabled(False)

        group = QActionGroup(menu)
        group.setExclusive(True)
        current = pq.normalize_quality_id(getattr(self, "_preview_quality_id", pq.DEFAULT_QUALITY))

        for preset in pq.PRESETS:
            action = menu.addAction(preset.label)
            action.setCheckable(True)
            action.setChecked(preset.id == current)
            action.setData(preset.id)
            group.addAction(action)

        def _on_quality_picked(action) -> None:
            if action is None:
                return
            pid = action.data()
            if pid:
                QTimer.singleShot(0, lambda p=str(pid): self.set_preview_quality(p))

        group.triggered.connect(_on_quality_picked)

        menu.addSeparator()
        footnote = menu.addAction("Does not affect export")
        footnote.setEnabled(False)

        anchor = getattr(self, "btn_preview_settings", None)
        if anchor is not None:
            menu.exec(anchor.mapToGlobal(anchor.rect().bottomLeft()))
        else:
            menu.exec()
