"""Update checking, downloading and installation, mixed into the main application."""
import logging
import os
import subprocess
import sys
import webbrowser

from PySide6.QtCore import QThread, QTimer, Signal
from PySide6.QtWidgets import QApplication

from steempeg.infra.paths import get_install_root, get_save_directory, open_path_with_default_app
from steempeg.services.release_catalog import (
    FetchError,
    LocalBackup,
    ReleaseEntry,
    find_local_backups,
)
from steempeg.services.update_job import UpdateJob, spawn_update_handler
from steempeg.ui import design_tokens as tok
from steempeg.ui.github_rate_limit_dialog import GitHubRateLimitDialog
from steempeg.ui.message_dialog import (
    steempeg_critical,
    steempeg_warning,
)
from steempeg.ui.settings_prefs import load_hide_release_notice_bell
from steempeg.ui.update_center import UpdateCenterDialog
from steempeg.ui.update_confirm_dialog import UpdateConfirmChoice, UpdateConfirmDialog
from steempeg.version import APP_VERSION_STR

_DOCUMENTATION_URL = "https://applejuicy23.github.io/steempeg/docs/"


class _SilentUpdateCheckThread(QThread):
    """Background GitHub catalog probe — never opens UI by itself."""

    finished_ok = Signal(list)
    finished_noop = Signal()

    def run(self):
        try:
            from steempeg.services.release_catalog import (
                fetch_releases,
                load_releases_cache,
                releases_cache_is_fresh,
            )

            if releases_cache_is_fresh():
                cached = load_releases_cache()
                if cached:
                    self.finished_ok.emit(cached)
                    return
            releases = fetch_releases()
            self.finished_ok.emit(releases)
        except FetchError:
            self.finished_noop.emit()
        except Exception:
            logging.exception("UPDATER: silent update check failed")
            self.finished_noop.emit()


class UpdaterMixin:
    def _sync_release_notice_bell_visibility(self, hidden: bool) -> None:
        button = getattr(getattr(self.ui, "title_bar", None), "btn_release_notices", None)
        if button is not None:
            button.setVisible(not hidden)
        popup = getattr(self, "_release_notices_popup", None)
        if hidden and popup is not None:
            popup.close()

    def start_release_notices(self) -> None:
        from steempeg.services.release_notices import NOTICES_URL
        from steempeg.ui.release_communication import request_release_json

        button = getattr(getattr(self.ui, "title_bar", None), "btn_release_notices", None)
        if button is None:
            return
        button.clicked.connect(self._open_release_notices)
        self._release_notices = []
        QTimer.singleShot(
            2500, self.ui,
            lambda: request_release_json(self.ui, NOTICES_URL, self._receive_release_notices, limit=65536),
        )

    def _receive_release_notices(self, payload) -> None:
        from steempeg.services.release_notices import notices_for_version

        self._release_notices = notices_for_version(payload, APP_VERSION_STR)
        popup = getattr(self, "_release_notices_popup", None)
        if popup is not None:
            popup.set_notices(self._release_notices, self._unread_release_notice_ids())
            if popup.isVisible():
                self._mark_release_notices_read()
        self._refresh_release_notice_bell()

    def _read_release_notice_ids(self) -> list[str]:
        saved = self.load_user_settings().get("read_release_notices", [])
        return [item for item in saved if isinstance(item, str)] if isinstance(saved, list) else []

    def _unread_release_notice_ids(self) -> set[str]:
        return {notice.id for notice in self._release_notices}.difference(self._read_release_notice_ids())

    def _refresh_release_notice_bell(self) -> None:
        button = self.ui.title_bar.btn_release_notices
        unread = self._unread_release_notice_ids()
        button.set_unread(
            len(unread),
            important=any(notice.critical and notice.id in unread for notice in self._release_notices),
        )

    def _open_release_notices(self) -> None:
        from steempeg.ui.release_communication import ReleaseNoticesPopup

        popup = getattr(self, "_release_notices_popup", None)
        if popup is not None:
            popup.close()
            return

        button = self.ui.title_bar.btn_release_notices
        popup = ReleaseNoticesPopup(button)
        popup.set_notices(self._release_notices, self._unread_release_notice_ids())
        self._release_notices_popup = popup
        button.set_panel_open(True)
        popup.closed.connect(self._on_release_notices_closed)
        popup.update_requested.connect(
            lambda: QTimer.singleShot(0, self.ui, self.check_for_updates)
        )
        popup.show()
        if popup.isVisible():
            self._mark_release_notices_read()
            self._refresh_release_notice_bell()

    def _mark_release_notices_read(self) -> None:
        # Save as soon as the inbox shows the notices, even if the app quits
        # before the user closes it. The open list can still show its New labels.
        read = self._read_release_notice_ids()
        already_read = set(read)
        new = [
            notice.id for notice in self._release_notices
            if notice.id not in already_read
        ]
        if new:
            self.save_user_settings("read_release_notices", (new + read)[:64])

    def _on_release_notices_closed(self) -> None:
        popup = self._release_notices_popup
        self._release_notices_popup = None
        self.ui.title_bar.btn_release_notices.set_panel_open(False)
        if popup is not None:
            popup.deleteLater()

    def show_first_launch_release_notes(self, updated_from=None, backup_folder=None) -> None:
        """Show highlights once after an upgrade, including the updater's first launch."""
        from steempeg.services.release_notices import release_key

        if getattr(self, "_release_welcome_checked", False):
            return
        if QApplication.activeModalWidget() is not None:
            from PySide6.QtCore import QTimer

            QTimer.singleShot(500, self.ui, lambda: self.show_first_launch_release_notes(updated_from, backup_folder))
            return
        self._release_welcome_checked = True
        last_version = self.load_user_settings().get("last_started_release")
        current = release_key(APP_VERSION_STR)
        last_key = release_key(last_version)
        previous = updated_from if release_key(updated_from) is not None else last_version
        previous_key = release_key(previous)
        if current is None or (last_key is not None and last_key >= current):
            return
        self.save_user_settings("last_started_release", APP_VERSION_STR)
        if previous_key is None or previous_key >= current:
            return
        self.show_update_success(str(previous).lstrip("vV"), backup_folder)

    def check_for_updates(self):
        """Open the Update Center to browse, install, or restore releases."""
        if getattr(self, "_active_update_center", None) is not None:
            return
        logging.info("--- UPDATER: Opening Update Center ---")
        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        spin = getattr(tb, "btn_check_updates", None) if tb is not None else None
        try:
            if spin is not None and hasattr(spin, "set_busy"):
                spin.set_busy(True)
            self._update_check_busy = not self._clips_loading_for_update_check()
            self._show_update_check_status()
            self._open_update_center()
        except Exception as e:
            logging.error(f"UPDATER: Critical exception: {e}")
            steempeg_critical(self.ui, "Updater Error", f"Could not open Update Center:\n{e}")
        finally:
            if spin is not None and hasattr(spin, "set_busy"):
                spin.set_busy(False)
            if tb is not None and hasattr(tb, "clear_shell_tool_hover"):
                tb.clear_shell_tool_hover()
            self._update_check_busy = False
            if not getattr(self, "_is_rendering", False):
                self.set_status("Ready")
            logging.info("--- UPDATER: check_for_updates finished ---")

    def _clips_loading_for_update_check(self) -> bool:
        return bool(
            getattr(self, "_clips_scan_active", False)
            or getattr(self, "_progressive_clips_worker", None) is not None
        )

    def _show_update_check_status(self) -> None:
        if self._update_check_busy and not (
            getattr(self, "_is_rendering", False)
            or self._clips_loading_for_update_check()
            or getattr(self, "_rendered_scan_active", False)
        ):
            self.set_status("Checking for updates…")

    def _finish_update_check_status(self) -> None:
        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        spin = getattr(tb, "btn_check_updates", None) if tb is not None else None
        if spin is not None and hasattr(spin, "set_busy"):
            spin.set_busy(False)
        self._update_check_busy = False
        if not getattr(self, "_is_rendering", False):
            self.set_status("Ready")

    def _resume_update_center_after_clip_scan(self) -> None:
        dialog = getattr(self, "_active_update_center", None)
        if dialog is None or self._clips_loading_for_update_check():
            return
        self._update_check_busy = True
        dialog.start_release_check()
        self._show_update_check_status()

    def schedule_silent_update_check(self, delay_ms: int = 2500) -> None:
        """Defer a quiet catalog check so the title-bar badge can appear."""
        from PySide6.QtCore import QTimer

        QTimer.singleShot(delay_ms, self._start_silent_update_check)

    def _start_silent_update_check(self) -> None:
        if getattr(self, "_silent_update_check_running", False):
            return
        self._silent_update_check_running = True
        thread = _SilentUpdateCheckThread(self.ui)
        self._silent_update_check_thread = thread
        thread.finished_ok.connect(self._on_silent_update_check_ok)
        thread.finished_noop.connect(self._on_silent_update_check_done)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_silent_update_check_done(self) -> None:
        self._silent_update_check_running = False

    def _on_silent_update_check_ok(self, releases: list) -> None:
        self._silent_update_check_running = False
        try:
            from steempeg.ui.settings_prefs import stamp_last_update_check

            stamp_last_update_check(self)
        except Exception:
            logging.exception("UPDATER: failed stamping last_update_check_ts")
        try:
            if not releases:
                self._set_title_bar_update_available(False)
                return
            from steempeg.services.release_catalog import newest_release, running_version_key, version_key

            latest_entry = newest_release(releases)
            if latest_entry is not None and version_key(latest_entry.version) > running_version_key():
                self._set_title_bar_update_available(
                    True, version=latest_entry.version_str
                )
            else:
                self._set_title_bar_update_available(False)
        except Exception:
            logging.exception("UPDATER: failed applying silent update result")
            self._set_title_bar_update_available(False)

    def _set_title_bar_update_available(
        self, available: bool, *, version: str | None = None
    ) -> None:
        if available:
            self._last_update_available_version = version
            try:
                from steempeg.ui.settings_prefs import load_hide_update_available_badge

                settings = {}
                if hasattr(self, "load_user_settings"):
                    settings = self.load_user_settings() or {}
                if load_hide_update_available_badge(settings):
                    available = False
            except Exception:
                logging.exception("UPDATER: failed reading hide_update_available_badge")
        tb = getattr(self.ui, "title_bar", None)
        if tb is None or not hasattr(tb, "set_update_available"):
            return
        tb.set_update_available(available, version=version)

    def _on_hide_update_available_badge(self) -> None:
        """Plaque «Never show again» — persist and hide immediately."""
        try:
            from steempeg.ui.settings_prefs import save_hide_update_available_badge

            save_hide_update_available_badge(self, True)
        except Exception:
            logging.exception("UPDATER: failed saving hide_update_available_badge")
        self._set_title_bar_update_available(False)

    def apply_hide_update_available_badge(self, hide: bool | None = None) -> None:
        """Refresh title-bar plaque visibility from prefs (Update Center unchanged)."""
        try:
            from steempeg.ui.settings_prefs import load_hide_update_available_badge

            if hide is None:
                settings = {}
                if hasattr(self, "load_user_settings"):
                    settings = self.load_user_settings() or {}
                hide = load_hide_update_available_badge(settings)
            else:
                hide = bool(hide)
        except Exception:
            logging.exception("UPDATER: failed applying hide_update_available_badge")
            return
        if hide:
            tb = getattr(self.ui, "title_bar", None)
            if tb is not None and hasattr(tb, "set_update_available"):
                tb.set_update_available(False)
            return
        version = getattr(self, "_last_update_available_version", None)
        if version:
            # Bypass the hide gate briefly: caller already decided hide is False.
            tb = getattr(self.ui, "title_bar", None)
            if tb is not None and hasattr(tb, "set_update_available"):
                tb.set_update_available(True, version=version)

    def _wire_title_bar_about_updates(self) -> None:
        tb = getattr(self.ui, "title_bar", None)
        if tb is None:
            return
        if getattr(tb, "_about_updates_wired", False):
            return
        tb._about_updates_wired = True
        if hasattr(tb, "about_requested"):
            tb.about_requested.connect(self.show_about_dialog)
        if hasattr(tb, "settings_requested"):
            tb.settings_requested.connect(self.show_settings_dialog)
        if hasattr(tb, "check_updates_requested"):
            tb.check_updates_requested.connect(self.check_for_updates)
        if hasattr(tb, "dev_requested"):
            tb.dev_requested.connect(self.show_dev_dialog)
        if hasattr(tb, "whats_new_requested"):
            tb.whats_new_requested.connect(self.show_whats_new)
            tb.help_requested.connect(self.open_documentation)
        self._sync_release_notice_bell_visibility(load_hide_release_notice_bell(self.load_user_settings()))
        if hasattr(tb, "kofi_requested"):
            from steempeg.ui.settings_prefs import load_hide_kofi

            tb.kofi_requested.connect(self.show_kofi_dialog)
            self._sync_title_bar_kofi(load_hide_kofi(self.load_user_settings()))
        if hasattr(tb, "update_available_clicked"):
            tb.update_available_clicked.connect(self.check_for_updates)
        if hasattr(tb, "hide_update_available_requested"):
            tb.hide_update_available_requested.connect(
                self._on_hide_update_available_badge
            )

    def _open_update_center(self):
        exe_dir = get_install_root()
        backups = find_local_backups(exe_dir)
        from steempeg.ui import ui_theme as ut

        if ut.get_ui_theme() == ut.UI_THEME_DEFAULT:
            theme = tok.chrome_theme_colors(
                getattr(self, "_chrome_theme", tok.DEFAULT_CHROME_THEME)
            )
        else:
            theme = ut.chrome_colors_for_active()
        keep_prefs = None
        try:
            from steempeg.ui.settings_prefs import load_update_keep_when

            keep_prefs = load_update_keep_when(self.load_user_settings() or {})
        except Exception:
            logging.exception("UPDATER: failed loading keep prefs")

        while True:
            dlg = UpdateCenterDialog(
                local_backups=backups,
                parent=self.ui,
                bar_color=theme["title_bar"],
                bg_color=theme["app_bg"],
                settings_host=self,
                keep_prefs=keep_prefs,
                defer_fetch=self._clips_loading_for_update_check(),
            )
            dlg.install_requested.connect(self._install_release_entry)
            dlg.restore_requested.connect(self._restore_local_backup)
            dlg.catalog_check_finished.connect(self._finish_update_check_status)

            reopen_after_limit = False

            def _on_rate_limited(info, has_cached_releases):
                nonlocal reopen_after_limit
                limit_dlg = GitHubRateLimitDialog(
                    info,
                    parent=self.ui,
                    has_cached_releases=has_cached_releases,
                    bar_color=theme["title_bar"],
                    bg_color=theme["app_bg"],
                )
                try:
                    limit_dlg.exec()
                    reopen_after_limit = limit_dlg.timer_completed
                finally:
                    limit_dlg.deleteLater()

            dlg.rate_limited.connect(_on_rate_limited)
            self._active_update_center = dlg
            try:
                dlg.exec()
            finally:
                self._active_update_center = None
                dlg.deleteLater()

            if not reopen_after_limit:
                break

        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        if tb is not None and hasattr(tb, "clear_shell_tool_hover"):
            tb.clear_shell_tool_hover()
        self._clear_update_chrome_hover()

    def _install_release_entry(self, entry: ReleaseEntry):
        if not entry.zip_url or not entry.zip_name:
            webbrowser.open(entry.html_url)
            return

        from steempeg.ui import ui_theme as ut

        theme = ut.chrome_colors_for_active()
        if ut.get_ui_theme() == ut.UI_THEME_DEFAULT:
            theme = tok.chrome_theme_colors(getattr(self, "_chrome_theme", tok.DEFAULT_CHROME_THEME))
        dlg = UpdateConfirmDialog(
            entry.version_str,
            parent=self.ui,
            bar_color=theme["title_bar"],
            bg_color=theme["app_bg"],
        )
        accepted = dlg.exec() == dlg.DialogCode.Accepted
        # Nested confirm eats Leave on title-bar Updates / traffic lights.
        self._clear_update_chrome_hover()
        if not accepted:
            return

        if dlg.choice == UpdateConfirmChoice.CANCEL:
            return

        keep_backup = dlg.choice == UpdateConfirmChoice.UPDATE_KEEP_BACKUP

        from steempeg.ui.settings_prefs import load_update_keep_when

        try:
            keep = load_update_keep_when(self.load_user_settings() or {})
        except Exception:
            keep = {
                "videos": True,
                "settings": True,
                "render_history": True,
                "presets": True,
            }

        job = UpdateJob(
            url=entry.zip_url,
            asset_name=entry.zip_name,
            from_version=APP_VERSION_STR,
            target_version=entry.version_str,
            keep_backup=keep_backup,
            exe_dir=get_install_root(),
            chrome_theme=getattr(self, "_chrome_theme", tok.DEFAULT_CHROME_THEME),
            expected_size=entry.zip_size,
            expected_sha256=entry.zip_sha256,
            keep_videos=bool(keep.get("videos", True)),
            keep_settings=bool(keep.get("settings", True)),
            keep_render_history=bool(keep.get("render_history", True)),
            keep_presets=bool(keep.get("presets", True)),
        )
        bridge = getattr(self, "_instance_bridge", None)
        if bridge is not None:
            try:
                close_fn = getattr(bridge, "close", None)
                if callable(close_fn):
                    close_fn()
                else:
                    server = getattr(bridge, "_server", None)
                    if server is not None:
                        server.close()
            except Exception as exc:
                logging.debug("Could not close instance bridge before update: %s", exc)
        lock = getattr(self, "_instance_lock", None)
        if lock is not None:
            try:
                lock.unlock()
            except Exception as exc:
                logging.debug("Could not unlock instance lock before update: %s", exc)
            try:
                delattr(self, "_instance_lock")
            except Exception:
                pass

        spawn_update_handler(job)
        self._allow_quit_past_tray()
        if sys.platform != "win32":
            ui = getattr(self, "ui", None)
            if ui is not None:
                try:
                    ui.hide()
                except Exception:
                    pass
            try:
                logging.shutdown()
            except Exception:
                pass
            os._exit(0)
        QApplication.quit()
        sys.exit(0)

    def _allow_quit_past_tray(self) -> None:
        """Tells the tray this is a real quit so closing the main window is not turned into hide."""
        tray = getattr(self, "_tray", None)
        if tray is not None:
            tray.mark_quitting()

    def _clear_update_chrome_hover(self) -> None:
        """Reset stuck hand-cursor / traffic-light hover after Update Center modals."""
        from steempeg.ui.widgets.dialog_chrome import SteempegDialog

        ui = getattr(self, "ui", None)
        tb = getattr(ui, "title_bar", None) if ui is not None else None
        if tb is not None:
            if hasattr(tb, "clear_shell_tool_hover"):
                tb.clear_shell_tool_hover()
            if hasattr(tb, "reset_traffic_lights"):
                tb.reset_traffic_lights()
        if ui is not None:
            try:
                ui.unsetCursor()
            except RuntimeError:
                pass
        for w in QApplication.topLevelWidgets():
            if isinstance(w, SteempegDialog):
                if hasattr(w, "reset_title_bar_chrome"):
                    w.reset_title_bar_chrome()
                try:
                    w.unsetCursor()
                except RuntimeError:
                    pass
        QApplication.restoreOverrideCursor()

    def _restore_local_backup(self, backup: LocalBackup):
        self.restore_local_backup(backup.folder_name)

    def show_update_success(self, old_version, backup_folder):
        """Show highlights for the installed release and offer access to its backup."""
        dialog = self._installed_release_dialog(old_version)
        backup_path = None
        if backup_folder and backup_folder != "None":
            backup_path = os.path.abspath(os.path.join(get_save_directory(), backup_folder))
        if backup_path and os.path.isdir(backup_path):
            def import_backup():
                dialog.accept()
                self._import_user_data_from_backup_path(backup_path, backup_folder)

            dialog.add_backup_actions(import_backup, lambda: open_path_with_default_app(backup_path))
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()

    def show_whats_new(self) -> None:
        if QApplication.activeModalWidget() is not None:
            return
        dialog = self._installed_release_dialog()
        try:
            dialog.exec()
        finally:
            dialog.deleteLater()
            self.ui.title_bar.clear_shell_tool_hover()

    def open_documentation(self) -> None:
        webbrowser.open(_DOCUMENTATION_URL)

    def _installed_release_dialog(self, previous=None):
        from steempeg.services.release_catalog import (
            API_BASE, CHANGELOG_INDEX_URL, CHANGELOG_RELEASES_URL, REPO, load_releases_cache,
        )
        from steempeg.services.release_notices import (
            base_release_version,
            release_key,
            release_lookup_keys,
        )
        from steempeg.ui.release_communication import (
            WhatsNewDialog, request_release_json,
        )

        lookup_keys = release_lookup_keys(APP_VERSION_STR)
        base_ver = base_release_version(APP_VERSION_STR) or APP_VERSION_STR

        def _pick_matching_row(rows, get_ver):
            if not isinstance(rows, list):
                return None
            for target_key in lookup_keys:
                for row in rows:
                    if release_key(get_ver(row)) == target_key:
                        return row
            return None

        entry = _pick_matching_row(
            list(load_releases_cache() or []),
            lambda item: item.version_str,
        )
        initial_tag = f"v{entry.version_str}" if entry is not None else f"v{base_ver}"
        url = f"https://github.com/{REPO}/releases/tag/{initial_tag}"
        slogan = entry.milestones[0].short_label if entry is not None and entry.milestones else ""
        dialog = WhatsNewDialog(APP_VERSION_STR, previous, url, self.ui, slogan=slogan)
        if previous is None:
            def find_slogan(payload):
                rows = payload.get("versions") if isinstance(payload, dict) else None
                row = _pick_matching_row(
                    rows,
                    lambda item: item.get("version") if isinstance(item, dict) else None,
                )
                if not isinstance(row, dict):
                    return
                label = row.get("major")
                if isinstance(label, str) and label.strip():
                    dialog.set_slogan(label)

            request_release_json(dialog, CHANGELOG_INDEX_URL, find_slogan, limit=1024 * 1024)
        if entry is not None and entry.body.strip():
            dialog.set_notes(entry.body, published_at=entry.published_at)
        else:
            dialog.set_notes_loading("Loading release notes…", status="Loading…")

            def _is_usable_release_row(row):
                if not isinstance(row, dict) or row.get("draft"):
                    return False
                body = row.get("body")
                return isinstance(body, str) and bool(body.strip())

            def set_release_notes(row):
                if not _is_usable_release_row(row):
                    return False
                if release_key(row.get("tag_name")) not in lookup_keys:
                    return False
                published_at = row.get("published_at")
                dialog.set_notes(
                    row["body"],
                    published_at=published_at if isinstance(published_at, str) else "",
                )
                tag_name = row.get("tag_name")
                if isinstance(tag_name, str) and tag_name.strip():
                    dialog.set_changelog_url(
                        f"https://github.com/{REPO}/releases/tag/{tag_name.strip()}"
                    )
                return True

            def load_github_notes(pages_reason: str = ""):
                dialog.set_notes_loading(
                    f"Steempeg changelog unavailable ({pages_reason}). Checking GitHub…"
                    if pages_reason else "Checking GitHub for release notes…",
                    status="Checking GitHub…",
                )
                candidate_tags = [f"v{APP_VERSION_STR}"]
                if base_ver != APP_VERSION_STR:
                    candidate_tags.append(f"v{base_ver}")

                def _try_tag(idx: int, prev_gh_reason: str = ""):
                    tag = candidate_tags[idx]

                    def on_github_payload(row):
                        if set_release_notes(row):
                            return
                        if idx + 1 < len(candidate_tags):
                            _try_tag(idx + 1, prev_gh_reason)
                            return
                        dialog.set_notes_error(
                            f"Release v{APP_VERSION_STR} has no published notes yet"
                        )

                    def on_github_error(gh_reason: str):
                        if idx + 1 < len(candidate_tags):
                            _try_tag(idx + 1, gh_reason)
                            return
                        detail = (
                            f"Website: {pages_reason}; GitHub: {gh_reason}"
                            if pages_reason else gh_reason
                        )
                        dialog.set_notes_error(detail)

                    request_release_json(
                        dialog, f"{API_BASE}/tags/{tag}", on_github_payload,
                        limit=4 * 1024 * 1024, on_error=on_github_error,
                    )

                _try_tag(0)

            def find_notes(payload):
                rows = payload.get("releases") if isinstance(payload, dict) else payload
                usable = [row for row in rows if _is_usable_release_row(row)] if isinstance(rows, list) else []
                matched = _pick_matching_row(usable, lambda item: item.get("tag_name"))
                if matched is None or not set_release_notes(matched):
                    load_github_notes("not listed on website yet")

            request_release_json(
                dialog, CHANGELOG_RELEASES_URL, find_notes, limit=4 * 1024 * 1024,
                on_error=load_github_notes,
            )

        return dialog

    def _import_user_data_from_backup_path(
        self, backup_path: str, backup_label: str = ""
    ) -> None:
        """Merge rendered_videos / Screenshots / cache from a backup into the live install."""
        from steempeg.services.backup_import import import_user_data_from_backup
        from steempeg.ui.message_dialog import steempeg_information
        from steempeg.ui.settings_prefs import load_update_keep_when

        if not backup_path or not os.path.isdir(backup_path):
            steempeg_warning(
                self.ui,
                "Import failed",
                f"Backup folder not found:\n{backup_label or backup_path}",
            )
            return

        try:
            keep = load_update_keep_when(self.load_user_settings() or {})
        except Exception:
            keep = None
        result = import_user_data_from_backup(
            backup_path, get_install_root(), keep=keep
        )
        folders = ", ".join(result.folders_touched) or "none"
        msg = (
            f"Copied {result.copied_files} file(s), "
            f"skipped {result.skipped_existing} existing.\n"
            f"Folders: {folders}."
        )
        if result.copied_files == 0 and result.skipped_existing == 0:
            msg = (
                "Nothing to import. That backup has no matching videos, "
                "Screenshots, or cache for the selected Keep when updating options "
                "(they may already be in the live install)."
            )
        if result.errors:
            msg += f"\n\n{len(result.errors)} error(s)."
        steempeg_information(self.ui, "Import from previous build", msg)
        if result.copied_files and hasattr(self, "scan_rendered_outputs"):
            try:
                self.scan_rendered_outputs()
            except Exception:
                pass

    def restore_local_backup(self, backup_folder_name: str):
        """Swap the live install with a backed-up tree (Windows .bat / Linux .sh)."""
        from steempeg.services.update_install import find_app_executable

        exe_dir = get_install_root()
        backup_path = os.path.join(exe_dir, backup_folder_name)
        if not os.path.isdir(backup_path):
            steempeg_warning(self.ui, "Restore Failed", f"Backup folder not found:\n{backup_folder_name}")
            return

        exe_name = find_app_executable(backup_path)
        staging_folder = f"pre_restore_v{APP_VERSION_STR}"
        pid = os.getpid()
        env = os.environ.copy()
        env.pop("_MEIPASS2", None)
        env.pop("_MEIPASS", None)

        if sys.platform == "win32":
            from steempeg.services.update_install import (
                _BAT_UNINSTALLER_GUARD,
                _bat_preserve_dir_guards,
                _bat_require_install_folder,
            )

            dir_guards = _bat_preserve_dir_guards("%%D")
            uninstaller_guard = _BAT_UNINSTALLER_GUARD
            folder_guard = _bat_require_install_folder("abort_restore")
            live_exe = find_app_executable(exe_dir)
            bat_path = os.path.join(exe_dir, "restore.bat")
            bat_content = f"""@echo off
title Steempeg Restore
echo Waiting for Steempeg to close completely...

:wait_loop
tasklist /FI "PID eq {pid}" | find "{pid}" > NUL
if errorlevel 1 goto restore
timeout /t 1 /nobreak > NUL
goto wait_loop

:restore
{folder_guard}echo Moving current version aside...
if exist "{staging_folder}" rd /S /Q "{staging_folder}"
mkdir "{staging_folder}"

for %%I in (*.*) do if /I not "%%I"=="restore.bat" {uninstaller_guard}move "%%I" "{staging_folder}\" > NUL
for /D %%D in (*) do (
    if /I not "%%D"=="{backup_folder_name}" if /I not "%%D"=="{staging_folder}" {dir_guards} (
        echo %%D| findstr /I /B /C:"old_version_v" /C:"pre_restore_v" > NUL
        if errorlevel 1 move "%%D" "{staging_folder}\" > NUL
    )
)

echo Restoring backup from {backup_folder_name}...
xcopy /S /E /Y /C /I "{backup_folder_name}\\*" ".\\" > NUL

echo Starting restored version...
start "" "{exe_name}"
del "%~f0"
exit /b

:abort_restore
>> "%TEMP%\\steempeg_update_install.log" echo %DATE% %TIME% restore aborted: folder is not named Steempeg (%CD%)
if exist "{live_exe}" start "" "{live_exe}"
del "%~f0"
"""
            with open(bat_path, "w", encoding="utf-8") as f:
                f.write(bat_content)
            subprocess.Popen([bat_path], shell=True, cwd=exe_dir, creationflags=0x08000000, env=env)
        else:
            from steempeg.services.update_install import (
                _PRESERVE_DIRS,
                _sh_require_install_folder,
            )

            keep_tests = " || ".join(
                f'[[ "$item" == "{name}" ]]' for name in sorted(_PRESERVE_DIRS)
            )
            sh_path = os.path.join(exe_dir, "restore.sh")
            sh_content = f"""#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
while kill -0 {pid} 2>/dev/null; do sleep 0.4; done
sleep 0.4
{_sh_require_install_folder(find_app_executable(exe_dir))}
rm -rf "{staging_folder}"
mkdir -p "{staging_folder}"
for item in * .[!.]* ..?*; do
  [[ -e "$item" ]] || continue
  [[ "$item" == "restore.sh" ]] && continue
  [[ "$item" == "{backup_folder_name}" ]] && continue
  [[ "$item" == "{staging_folder}" ]] && continue
  {keep_tests} && continue
  [[ "$item" == old_version_v* || "$item" == pre_restore_v* ]] && continue
  mv -- "$item" "{staging_folder}/"
done
cp -a "{backup_folder_name}"/. .
chmod +x "{exe_name}" Steempeg-linux Steempeg.sh Steempeg Steempeg-steamdeck 2>/dev/null || true
chmod +x bin/ffmpeg bin/ffprobe 2>/dev/null || true
if [[ -d venv/bin ]]; then chmod -R a+x venv/bin 2>/dev/null || true; fi
rm -f "$0"
exec ./"{exe_name}"
"""
            with open(sh_path, "w", encoding="utf-8", newline="\n") as f:
                f.write(sh_content)
            os.chmod(sh_path, 0o755)
            subprocess.Popen(["/bin/bash", sh_path], cwd=exe_dir, start_new_session=True, env=env)

        self._allow_quit_past_tray()
        QApplication.quit()
        sys.exit(0)
