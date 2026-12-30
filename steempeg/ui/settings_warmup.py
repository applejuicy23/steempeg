"""Offscreen warmup and snapshot helpers for SettingsDialog."""
from __future__ import annotations

import logging
import time
from copy import deepcopy
from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication
from steempeg.ui import design_tokens as tok
from steempeg.ui.app_events import install_app_filter, remove_app_filter
from steempeg.ui.clip_card_style import get_clip_card_style
from steempeg.ui.player_header_size import get_player_header_size
from steempeg.ui.player_boost import get_speed_boost_ceiling, get_volume_boost_ceiling
from steempeg.ui.timeline_strip_size import get_timeline_strip_size
from steempeg.ui import settings_layouts
from steempeg.ui.settings_prefs import KEY_INTERFACE_SCALE

# Keys that refresh_before_opening() always re-syncs from live settings/controller state,
# so a QT Live scale save must not discard an already prepared SettingsDialog.
_LIVE_REFRESHED_KEYS = frozenset((KEY_INTERFACE_SCALE,))


def _load_settings(app) -> dict:
    try:
        return app.load_user_settings() or {}
    except Exception:
        return {}


class _SettingsSnapshot(dict):
    """Record preferences consumed by the form so unrelated saves keep it warm."""

    def __init__(self, settings: dict):
        super().__init__(deepcopy(settings))
        # Form builders migrate a few legacy values in place. Compare against
        # the original input so that normalization alone cannot invalidate it.
        self._original = deepcopy(settings)
        self.read_keys = set()

    def get(self, key, default=None):
        self.read_keys.add(key)
        return super().get(key, default)

    def __getitem__(self, key):
        self.read_keys.add(key)
        return super().__getitem__(key)

    def __contains__(self, key):
        self.read_keys.add(key)
        return super().__contains__(key)

    def matches(self, current: dict) -> bool:
        # Some preference loaders replace an empty dict with their defaults.
        if not self._original:
            return not current
        missing = object()
        return all(
            self._original.get(key, missing) == current.get(key, missing)
            for key in self.read_keys
            if key not in _LIVE_REFRESHED_KEYS
        )

    def sync_live_keys(self, current: dict) -> None:
        """Mirror externally updated live-refreshed keys into the snapshot baseline."""
        if not isinstance(current, dict):
            return
        for key in _LIVE_REFRESHED_KEYS:
            if key in current:
                self._original[key] = deepcopy(current[key])
            elif key in self._original:
                del self._original[key]

    def record_save(self, previous: dict, updates: dict) -> None:
        """Keep a form current for its own writes, but invalidate external edits."""
        if self.matches(previous):
            self._original.update(deepcopy(updates))


class _SettingsWarmup(QObject):
    """Prepare and retain one stock Settings form when it still matches saved preferences."""

    # Passive MouseMove must not delay warmup while the pointer heads to Settings.
    _INPUT_EVENTS = frozenset((QEvent.Type.MouseButtonPress,
                               QEvent.Type.KeyPress, QEvent.Type.Wheel, QEvent.Type.TouchUpdate))
    _STEP_BUDGET_S = 0.012
    _STEP_INTERVAL_MS = 8
    _INPUT_COOLDOWN_S = 0.15
    _INPUT_RETRY_MS = 80
    _UI_BUSY = (
        "_startup_settle_active",
        "_scan_flush_scheduled",
        "_rendered_restore_chunk_scheduled",
    )
    _UI_BUSY_RETRY_MS = 50
    _BUSY_RETRY_MS = 150

    def __init__(self, app):
        super().__init__(app.ui)
        self.app = app
        self.dialog = None
        self.snapshot = None
        self.context = None
        self.last_input = 0.0
        self.slowest_step = 0.0
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._step)

    def schedule(self, delay_ms: int = 750) -> None:
        install_app_filter(QApplication.instance(), self, *self._INPUT_EVENTS)
        self.timer.start(max(0, int(delay_ms)))

    def eventFilter(self, watched, event):  # noqa: N802
        if event.type() in self._INPUT_EVENTS:
            self.last_input = time.monotonic()
        return False

    def _stop(self) -> None:
        self.timer.stop()
        remove_app_filter(QApplication.instance(), self)

    def _context(self) -> tuple:
        from steempeg.ui import ui_theme

        screen = self.app.ui.screen()
        return (
            self.app.ui, bool(getattr(self.app, "_portable_shell", False)),
            ui_theme.active_palette().name, tok.FONT_APP, QApplication.font().toString(),
            screen.name() if screen else None, screen.logicalDotsPerInch() if screen else None,
            get_clip_card_style(), get_player_header_size(), get_timeline_strip_size(),
            get_volume_boost_ceiling(), get_speed_boost_ceiling(),
        )

    def _discard(self) -> None:
        if self.dialog is not None:
            self.dialog._form_builder = None
            self.dialog.deleteLater()
        self.dialog = self.snapshot = self.context = None

    def _step(self) -> None:
        if not self.app.ui.isVisible():
            self.timer.start(750)
            return
        if (QApplication.activeModalWidget() is not None
                or getattr(self.app, "_app_settings_open", False)
                or QApplication.mouseButtons() != Qt.MouseButton.NoButton
                or getattr(self.app, "_is_switching", False)
                or getattr(self.app, "_awaiting_first_frame", False)):
            self.timer.start(self._BUSY_RETRY_MS)
            return
        if any(getattr(self.app, key, False) for key in self._UI_BUSY):
            self.timer.start(self._UI_BUSY_RETRY_MS)
            return
        if time.monotonic() - self.last_input < self._INPUT_COOLDOWN_S:
            self.timer.start(self._INPUT_RETRY_MS)
            return
        t0 = time.perf_counter()
        deadline = t0 + self._STEP_BUDGET_S
        try:
            context = self._context()
            if self.dialog is not None and context != self.context:
                self._discard()
            if self.dialog is None:
                self.slowest_step = 0.0
                self.snapshot = _SettingsSnapshot(_load_settings(self.app))
                self.context = context
                from steempeg.ui.settings_dialog import SettingsDialog

                self.dialog = SettingsDialog(self.app, prepared_settings=self.snapshot)
                ready = False
            else:
                ready = False
            while not ready:
                ready = self.dialog.prepare_next_step()
                if ready or time.perf_counter() >= deadline:
                    break
            if ready:
                settings_layouts.warm_rail_glyph_cache()
            self.slowest_step = max(self.slowest_step, time.perf_counter() - t0)
            if ready:
                logging.info("Settings warmup: all pages ready, longest slice %.1f ms",
                             self.slowest_step * 1000)
                self._stop()
            else:
                self.timer.start(self._STEP_INTERVAL_MS)
        except Exception:
            self._stop()
            self._discard()
            logging.exception("Settings warmup failed; normal opening remains available")

    def take(self) -> SettingsDialog | None:
        self._stop()
        if self.dialog is None:
            return None
        try:
            current = _load_settings(self.app)
            ctx_match = self.context == self._context()
            snap_match = self.snapshot.matches(current)
            if ctx_match and snap_match:
                prep_at = time.perf_counter()
                self.dialog.finish_preparation()
                finish_prep_ms = (time.perf_counter() - prep_at) * 1000
                # A partial build may discover additional preference dependencies.
                if self.snapshot.matches(current):
                    dialog = self.dialog
                    refresh_at = time.perf_counter()
                    dialog.refresh_before_opening(current)
                    self.snapshot.sync_live_keys(current)
                    refresh_ms = (time.perf_counter() - refresh_at) * 1000
                    dialog._last_finish_prep_ms = finish_prep_ms
                    dialog._last_refresh_ms = refresh_ms
                    self.dialog = None
                    return dialog
                logging.debug(
                    "Settings warmup invalidated after finish_preparation (snapshot_match=False)"
                )
            else:
                logging.debug(
                    "Settings warmup invalidated before open (context_match=%s snapshot_match=%s)",
                    ctx_match,
                    snap_match,
                )
        except Exception:
            logging.exception("Could not open prepared Settings; rebuilding")
        self._discard()
        return None

    def build_for_opening(self, *, between_steps=None) -> SettingsDialog:
        """Build a stock form now, optionally yielding to the startup splash."""
        self.snapshot = _SettingsSnapshot(_load_settings(self.app))
        self.context = self._context()
        from steempeg.ui.settings_dialog import SettingsDialog

        dialog = SettingsDialog(self.app, prepared_settings=self.snapshot)
        while not dialog.prepare_next_step():
            if between_steps is not None:
                between_steps()
        return dialog

    def retain(self, dialog: SettingsDialog) -> bool:
        """Cache a clean form only while its preferences and presentation still match."""
        if (
            self.snapshot is None
            or dialog._form_has_unsaved_changes()
            or self.context != self._context()
            or not self.snapshot.matches(_load_settings(self.app))
        ):
            self.snapshot = self.context = None
            return False
        # Match the initial navigation on a fresh open. Do this while hidden.
        dialog._settings_search.clear()
        tabs = dialog._settings_tabs
        for index in range(tabs.count()):
            tabs.widget(index).verticalScrollBar().setValue(0)
        tabs.setCurrentIndex(0)
        self.dialog = dialog
        return True


def schedule_settings_warmup(app, *, initial_delay_ms: int = 250) -> None:
    """Warm Settings pages in short idle slices after the main window is shown."""
    warmup = getattr(app, "_settings_warmup", None)
    if warmup is None:
        warmup = app._settings_warmup = _SettingsWarmup(app)
    if warmup.dialog is None:
        warmup.schedule(delay_ms=initial_delay_ms)
