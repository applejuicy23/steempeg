"""Render status indicator, pulsing dot animations, and player-header summary chrome."""
from __future__ import annotations

from steempeg.ui import design_tokens as tok
import logging
import math
import os
import re
import time
from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFontMetrics, QPixmap
from steempeg.core.games import game_icon_cache_path
from steempeg.ui.design_tokens import ACCENT_PRIMARY
from steempeg.core.dash import health
from steempeg.infra.paths import get_resource_path, open_path_with_default_app
from steempeg.ui.icon_assets import (
    LOADING_WAVE_PHASE_STEP,
    LOADING_WAVE_TICK_MS,
    UPDATE_ARROWS_DEG_PER_TICK,
    UPDATE_ARROWS_TICK_MS,
    render_status_circle_frame,
    loading_wave_frame,
    update_arrows_spin_frame,
)
from steempeg.ui.pro_appearance import accent_color, render_status_color
from steempeg.render.queue import (
    JobStatus,
    STATUS_COLORS,
    STATUS_HEADER_LABELS,
    resolve_job_game_icon_path,
)
from steempeg.render.queue_display import dash_job_summary_parts
from steempeg.ui.render_control.constants import _TRANSIENT_STATUS_MS


class RenderStatusChromeMixin:
    """Mixin slice extracted from ``steempeg.ui.render_controller.RenderMixin``."""

    def _on_render_progress(self, msg):
        """Helper to safely receive thread signals on the main GUI thread."""
        if getattr(self, "_queue_batch_active", False):
            total = max(1, int(getattr(self, "_batch_total", 0) or 0))
            current = max(1, min(int(getattr(self, "_batch_current", 0) or 0), total))
            batch = f"({current}/{total})"
            if msg.startswith("Rendering"):
                msg = msg.replace("Rendering", f"Rendering {batch}", 1)
            else:
                msg = f"{batch} {msg}"
        self._last_render_progress_text = msg
        if not getattr(self, "_encode_paused", False) and not getattr(self, "_render_cancelling", False):
            self.update_status_indicator(msg, "rendering")

    @staticmethod
    def _format_pct_label(percent):
        percent = max(0.0, min(100.0, float(percent)))
        if percent >= 100:
            return "100%"
        if percent <= 0:
            return "0%"
        rounded = round(percent, 1)
        if rounded == int(rounded):
            return f"{int(rounded)}%"
        return f"{rounded:.1f}%"

    def _cancel_transient_status_timer(self) -> None:
        timer = getattr(self, "_transient_status_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _schedule_transient_status_clear(self, ms: int = _TRANSIENT_STATUS_MS) -> None:
        timer = getattr(self, "_transient_status_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._clear_transient_status)
            self._transient_status_timer = timer
        else:
            timer.stop()
        timer.start(max(500, int(ms)))

    def _clear_transient_status(self) -> None:
        if getattr(self, "_is_rendering", False):
            return
        self.update_status_indicator("Ready", "ready")

    @staticmethod
    def _elide_status_label_text(label, full_text: str) -> str:
        """Keep «Loading N/M —» visible; elide only the game/file name tail."""
        metrics = QFontMetrics(label.font())
        max_w = label.maximumWidth() if label.maximumWidth() > 0 else 280
        if full_text.startswith("Loading "):
            match = re.match(r"^(Loading \d+/\d+ — )(.+)$", full_text)
            if match:
                prefix, tail = match.group(1), match.group(2)
                tail_budget = max(24, max_w - metrics.horizontalAdvance(prefix))
                if metrics.horizontalAdvance(tail) > tail_budget:
                    tail = metrics.elidedText(tail, Qt.TextElideMode.ElideRight, tail_budget)
                return prefix + tail
        return metrics.elidedText(full_text, Qt.TextElideMode.ElideRight, max_w)

    def update_status_indicator(
        self,
        text,
        state="ready",
        *,
        scan_phase: str | None = None,
        status_tooltip: str | None = None,
    ):
        """Update the macOS-style status dot, label, progress bar and percent label."""
        if not hasattr(self.ui, 'label_status'):
            return
        if state == "rendering" and re.match(r"^(?:\(\d+/\d+\) )?Fixing ", str(text)):
            state = "fixing"
        if state != "accent":
            self._cancel_transient_status_timer()
        # While the library scan is running, ignore unrelated "Ready" updates that
        # would reset the progress bar mid-load (settings callbacks, layout refresh, etc).
        if getattr(self, "_clips_scan_active", False) and scan_phase is None and state == "ready":
            return
        if getattr(self, "_rendered_scan_active", False) and scan_phase is None and state == "ready":
            return
        # While Steam icons/names refresh after Full (or Refresh ▾), ignore stray Ready.
        if (
            getattr(self, "_steam_meta_refresh_active", False)
            and scan_phase is None
            and state == "ready"
        ):
            return
        # Live encode: never let a stray Ready (e.g. old Render Settings open path)
        # wipe Part N% / the progress strip.
        if (
            scan_phase is None
            and state == "ready"
            and getattr(self, "_is_rendering", False)
        ):
            return
        if getattr(self, "_update_check_busy", False) and scan_phase is None and state == "ready":
            text, state = "Checking for updates…", "busy"

        # Queue owns the idle Ready cluster: numbered coloured badge, not plain green.
        # Digit = next-to-render only (never the selected clip).
        if (
            scan_phase is None
            and state in ("ready", "success")
            and not getattr(self, "_is_rendering", False)
            and self._sync_dash_queue_status_chrome()
        ):
            return

        colors = {
            "ready": "#4CAF50",
            "preparing": "#a970ff",
            "rendering": STATUS_COLORS[JobStatus.RENDERING],
            "fixing": STATUS_COLORS[JobStatus.RENDERING],
            "busy": "#a871ff",
            "paused": "#ffcc00",
            "error": "#ff4444",
            "success": "#4CAF50",
            "cancelling": "#ff4444",
            "cancelled": "#ff4444",
            "accent": ACCENT_PRIMARY,
        }
        color = colors.get(state, "#a871ff")
        if state in ("busy", "accent"):
            color = accent_color(color)
        queue_index = None
        job = None
        if self._queue_is_active():
            # Badge tracks next-to-render / live encode — not library selection.
            job = self._dash_ready_queue_job()
            if job is not None:
                queue_index = int(getattr(job, "queue_index", 0) or 0) or None
                if state in ("rendering", "fixing", "busy") and job.status == JobStatus.RENDERING:
                    color = render_status_color(JobStatus.RENDERING)
                elif state == "error":
                    color = render_status_color(JobStatus.ERROR)
                elif state == "paused":
                    color = colors["paused"]
        preserve_progress = state in ("cancelling", "cancelled", "paused")

        display_text = str(text)
        percent = None

        pct_match = re.search(r'\((\d+(?:\.\d+)?)%\)', display_text)
        if pct_match:
            percent = max(0.0, min(100.0, float(pct_match.group(1))))
            display_text = re.sub(r'\s*\(\d+(?:\.\d+)?%\)', '', display_text).strip()

        if state == "rendering" and not display_text:
            display_text = "Rendering"

        # Library Loading/search: three-dot purple wave — never the queue index
        # digit, even when Render Queue owns the strip.
        # Update-check busy: spinning purple update arrows (badge-sized).
        # (Render progress itself uses state=rendering and keeps the badge.)
        library_scan_busy = (
            scan_phase is not None
            or getattr(self, "_clips_scan_active", False)
            or getattr(self, "_rendered_scan_active", False)
        )
        update_check_busy = (
            getattr(self, "_update_check_busy", False)
            and not library_scan_busy
            and not getattr(self, "_is_rendering", False)
        )
        suppress_queue_badge = library_scan_busy or update_check_busy
        self._status_indicator_state = state
        if state == "fixing":
            self._paint_status_dot_plain(color)
        elif update_check_busy:
            self._paint_status_dot_update_spin(color)
        elif library_scan_busy:
            self._paint_status_dot_loading_wave(color)
        elif queue_index and self._queue_is_active() and not suppress_queue_badge:
            # Numbered queue badge only — Rendering/Completed glyphs live on the
            # player-header plaque (label_playback_badge), never Part/progress chrome.
            self._paint_status_dot_queue_badge(queue_index, color)
        else:
            self._paint_status_dot_plain(color)

        status_label = self.ui.label_status
        dense = getattr(self, "_ui_density", None)
        status_font = self._footer_interface_scale().pixels(int(getattr(dense, "dash_font", 14) or 14))
        self._status_indicator_color = color
        status_label.setStyleSheet(
            f"background: transparent; border: none; font-size: {status_font}px; font-weight: bold; "
            f"color: {color}; font-family: Segoe UI, Arial, sans-serif;"
        )
        full_text = display_text
        display_text = self._elide_status_label_text(status_label, full_text)
        status_label.setText(display_text)
        if status_tooltip:
            tip = status_tooltip
        elif full_text != display_text:
            tip = full_text
        else:
            tip = ""
        status_label.setToolTip(tip)

        if state == "success":
            percent = 100.0
        elif state in ("ready", "preparing", "error", "accent"):
            percent = 0.0
        # busy/rendering: keep percent parsed from "(N%)" in the status text

        if hasattr(self.ui, 'progress_render'):
            bar = self.ui.progress_render
            if hasattr(bar, 'set_progress'):
                if scan_phase == "search" and hasattr(bar, "set_scan_bounce"):
                    bar.set_scan_bounce()
                elif scan_phase == "loading" and percent is not None and hasattr(bar, "set_loading_progress"):
                    bar.set_loading_progress(percent)
                elif percent is not None:
                    bar.set_progress(percent)
                elif state == "success":
                    bar.set_progress(100.0)
                elif not preserve_progress and state in ("ready", "error", "accent"):
                    bar.set_progress(0.0)
                elif state == "busy" and hasattr(bar, "set_scan_bounce"):
                    bar.set_scan_bounce()
                bar.set_state({"accent": "ready", "fixing": "rendering"}.get(state, state))
            else:
                if percent is not None:
                    bar.setValue(int(percent * 10))
                elif state == "success":
                    bar.setValue(1000)
                elif not preserve_progress and state in ("ready", "error", "accent"):
                    bar.setValue(0)
                bar.setTextVisible(False)
                chunk = (
                    "qlineargradient(spread:pad, x1:0, y1:0, x2:1, y2:0, stop:0 #6b5a8e, stop:1 #b29ae7)"
                    if state in ("rendering", "fixing")
                    else color
                )
                bar.setStyleSheet(f"""
                    QProgressBar {{
                        background-color: #414141;
                        border: none;
                        border-radius: 3px;
                        min-height: 6px;
                        max-height: 6px;
                    }}
                    QProgressBar::chunk {{
                        background-color: {chunk};
                        border-radius: 3px;
                    }}
                """)

        if hasattr(self, 'label_pct'):
            if scan_phase == "search":
                self.label_pct.setText("")
            elif percent is not None:
                self.label_pct.setText(self._format_pct_label(percent))
            elif state == "success":
                self.label_pct.setText("100%")
            elif not preserve_progress and state in ("ready", "error", "accent"):
                self.label_pct.setText("0%")

        strip_state = "ready" if state == "accent" else state
        self._sync_portable_render_strip(full_text, strip_state, percent, color=color)
        self._maybe_reglue_dash_after_startup_status()

    def _maybe_reglue_dash_after_startup_status(self) -> None:
        """Ready / queue badge can grow the dash after it was glued — re-pin.

        Cold start used to glue the Like a Portable strip, then stamp Ready
        (12px dot → 24px queue badge). The pane stayed locked to the short
        height — Ready peeked above a sunken panel until a later timer fixed it.
        """
        if not (
            getattr(self, "_startup_settle_active", False)
            or getattr(self, "_startup_dash_glue_grace", False)
        ):
            return
        try:
            if not self._desktop_render_layout_is_portable_like():
                return
            self._settle_portable_like_dash()
        except Exception:
            logging.debug("startup Ready→dash re-glue skipped", exc_info=True)

    def _status_dot_widget(self):
        """Visible status chrome dot — portable strip when shell is active."""
        if getattr(self, "_portable_shell", False):
            strip = getattr(self, "_portable_render_strip", None)
            strip_dot = getattr(strip, "status_dot", None) if strip is not None else None
            if strip_dot is not None:
                return strip_dot
        return getattr(self, "status_dot", None)

    def _stop_status_dot_update_spin(self) -> None:
        """Stop update-check arrows and clear pixmap from the status dot."""
        timer = getattr(self, "_status_update_spin_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._status_update_spin_angle = 0.0
        self._status_update_spin_active = False
        dots = [getattr(self, "status_dot", None)]
        strip = getattr(self, "_portable_render_strip", None)
        if strip is not None:
            dots.append(getattr(strip, "status_dot", None))
        for dot in dots:
            if dot is None:
                continue
            try:
                dot.setPixmap(QPixmap())
            except RuntimeError:
                pass

    def _stop_status_dot_loading_wave(self) -> None:
        """Stop library-loading wave dots and clear pixmap from the status chrome."""
        timer = getattr(self, "_status_loading_wave_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._status_loading_wave_phase = 0.0
        self._status_loading_wave_active = False
        dots = [getattr(self, "status_dot", None)]
        strip = getattr(self, "_portable_render_strip", None)
        if strip is not None:
            dots.append(getattr(strip, "status_dot", None))
        for dot in dots:
            if dot is None:
                continue
            try:
                dot.setPixmap(QPixmap())
            except RuntimeError:
                pass

    def _paint_status_dot_update_spin(self, color: str) -> None:
        """Spinning purple update.png — same asset/cadence as portable Updates."""
        self._stop_status_render_pulse()
        if getattr(self, "_status_loading_wave_active", False):
            self._stop_status_dot_loading_wave()
        dot = self._status_dot_widget()
        if dot is None:
            return
        dense = getattr(self, "_ui_density", None)
        # Match Ready queue number badge circle (comfort 24 / compact 22).
        sz = 22 if dense is not None and getattr(dense, "compact", False) else 24
        px = self._footer_interface_scale().pixels
        glyph = px(max(14, sz - 4))
        sz = px(sz)
        self._status_indicator_color = color
        self._status_update_spin_color = color
        self._status_update_spin_size = sz
        self._status_update_spin_glyph = glyph
        self._status_update_spin_active = True
        if not hasattr(self, "_status_update_spin_angle"):
            self._status_update_spin_angle = 0.0

        dot.setFixedSize(sz, sz)
        dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dot.setText("")
        dot.setStyleSheet("background: transparent; border: none;")

        timer = getattr(self, "_status_update_spin_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(UPDATE_ARROWS_TICK_MS)
            timer.timeout.connect(self._on_status_update_spin_tick)
            self._status_update_spin_timer = timer
        self._refresh_status_update_spin_frame()
        if not timer.isActive():
            timer.start()

    def _on_status_update_spin_tick(self) -> None:
        if not getattr(self, "_status_update_spin_active", False):
            self._stop_status_dot_update_spin()
            return
        if not getattr(self, "_update_check_busy", False):
            self._stop_status_dot_update_spin()
            return
        self._status_update_spin_angle = (
            float(getattr(self, "_status_update_spin_angle", 0.0))
            + UPDATE_ARROWS_DEG_PER_TICK
        ) % 360.0
        self._refresh_status_update_spin_frame()

    def _refresh_status_update_spin_frame(self) -> None:
        dot = self._status_dot_widget()
        if dot is None:
            return
        color = getattr(self, "_status_update_spin_color", "#a871ff")
        sz = int(getattr(self, "_status_update_spin_size", 24) or 24)
        glyph = int(getattr(self, "_status_update_spin_glyph", max(14, sz - 4)) or sz)
        angle = float(getattr(self, "_status_update_spin_angle", 0.0))
        frame = update_arrows_spin_frame(color, sz, angle, glyph_size=glyph)
        try:
            dot.setPixmap(frame)
        except RuntimeError:
            self._stop_status_dot_update_spin()

    def _paint_status_dot_loading_wave(self, color: str) -> None:
        """Three purple dots bouncing in a wave — library Loading / search busy."""
        self._stop_status_render_pulse()
        if getattr(self, "_status_update_spin_active", False):
            self._stop_status_dot_update_spin()
        dot = self._status_dot_widget()
        if dot is None:
            return
        dense = getattr(self, "_ui_density", None)
        # Same height as queue badge / update-spin; slightly wider for three dots.
        h = 22 if dense is not None and getattr(dense, "compact", False) else 24
        px = self._footer_interface_scale().pixels
        w, h = px(28 if h <= 22 else 32), px(h)
        self._status_indicator_color = color
        self._status_loading_wave_color = color
        self._status_loading_wave_size = (w, h)
        self._status_loading_wave_active = True
        if not hasattr(self, "_status_loading_wave_phase"):
            self._status_loading_wave_phase = 0.0

        dot.setFixedSize(w, h)
        dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        dot.setText("")
        dot.setStyleSheet("background: transparent; border: none;")

        timer = getattr(self, "_status_loading_wave_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(LOADING_WAVE_TICK_MS)
            timer.timeout.connect(self._on_status_loading_wave_tick)
            self._status_loading_wave_timer = timer
        self._refresh_status_loading_wave_frame()
        if not timer.isActive():
            timer.start()

    def _on_status_loading_wave_tick(self) -> None:
        # Stop only via paint restore paths (plain / queue badge / update-spin).
        # Do not key off scan flags here — brief gaps (clips done → rendered
        # search) would kill the wave while status text is still Loading/search.
        if not getattr(self, "_status_loading_wave_active", False):
            self._stop_status_dot_loading_wave()
            return
        self._status_loading_wave_phase = (
            float(getattr(self, "_status_loading_wave_phase", 0.0))
            + LOADING_WAVE_PHASE_STEP
        )
        self._refresh_status_loading_wave_frame()

    def _refresh_status_loading_wave_frame(self) -> None:
        dot = self._status_dot_widget()
        if dot is None:
            return
        color = getattr(self, "_status_loading_wave_color", "#a871ff")
        size = getattr(self, "_status_loading_wave_size", (32, 24))
        try:
            w, h = int(size[0]), int(size[1])
        except (TypeError, ValueError, IndexError):
            w, h = 32, 24
        phase = float(getattr(self, "_status_loading_wave_phase", 0.0))
        frame = loading_wave_frame(color, w, h, phase)
        try:
            dot.setPixmap(frame)
        except RuntimeError:
            self._stop_status_dot_loading_wave()

    def _paint_status_dot_plain(self, color: str) -> None:
        self._paint_status_circle(color)

    def _paint_status_dot_queue_badge(self, index: int, color: str) -> None:
        self._paint_status_circle(color, index=max(1, index))

    def _stop_status_render_pulse(self) -> None:
        timer = getattr(self, "_status_render_pulse_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def _repaint_status_dot_margin(self, dot) -> None:
        parent = dot.parentWidget()
        if parent is not None:
            parent.update(dot.geometry().adjusted(-2, -2, 2, 2))

    def _repaint_render_status_frame(self) -> None:
        frame = getattr(self.ui, "frame_status", None)
        if frame is not None:
            frame.update()
        dash = getattr(self, "render_dashboard", None)
        if dash is not None:
            dash.update()

    def _refresh_status_render_pulse(self) -> None:
        dot = self._status_dot_widget()
        if dot is None or getattr(self, "_status_indicator_state", None) != "rendering":
            self._stop_status_render_pulse()
            return
        elapsed = time.monotonic() - self._status_render_pulse_started
        scale = 0.92 + 0.08 * math.cos(math.tau * elapsed / 1.35)
        dot.setPixmap(render_status_circle_frame(
            self._status_indicator_color, dot.width(), "rendering",
            scale=scale, dpr=dot.devicePixelRatioF(),
        ))
        self._repaint_status_dot_margin(dot)

    def _paint_status_circle(self, color: str, *, index: int | None = None) -> None:
        state = getattr(self, "_status_indicator_state", "ready")
        pulse = index is None and state == "rendering"
        if not pulse:
            self._stop_status_render_pulse()
        if getattr(self, "_status_update_spin_active", False):
            self._stop_status_dot_update_spin()
        if getattr(self, "_status_loading_wave_active", False):
            self._stop_status_dot_loading_wave()
        dot = self._status_dot_widget()
        if dot is None:
            return
        dense = getattr(self, "_ui_density", None)
        sz = 22 if dense is not None and getattr(dense, "compact", False) else 24
        px = self._footer_interface_scale().pixels
        font = px(12 if sz <= 22 else 13)
        sz = px(sz)
        dot.setFixedSize(sz, sz)
        dot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        # Construction pins Ready cluster to 24px (plain 12px dot). Grow with badge
        # so «Ready» + digit are not clipped — that clip read as READY above a
        # sunken button strip on cold start.
        cluster = None
        try:
            cluster = dot.parentWidget()
            if cluster is not None:
                cluster = cluster.parentWidget()
            if cluster is not None and cluster.maximumHeight() < sz:
                cluster.setFixedHeight(sz)
            col = dot.parentWidget()
            if col is not None and col.maximumHeight() < sz:
                col.setFixedHeight(sz)
                col.setMinimumWidth(max(int(col.minimumWidth()), px(40)))
        except RuntimeError:
            pass
        self._status_indicator_color = color
        if index is not None:
            ink = "#ffffff" if color.lower() == STATUS_COLORS[JobStatus.ERROR] else "#1a1a1a"
            dot.setText(str(index))
            dot.setStyleSheet(
                f"background-color: {color}; color: {ink}; border-radius: {sz // 2}px; "
                f"font-size: {font}px; font-weight: 800; font-family: {tok.FONT_APP};"
            )
            self._repaint_status_dot_margin(dot)
            return

        dot.setStyleSheet("background: transparent; border: none;")
        if not pulse:
            dot.setPixmap(render_status_circle_frame(color, sz, state, dpr=dot.devicePixelRatioF()))
            self._repaint_status_dot_margin(dot)
            return

        timer = getattr(self, "_status_render_pulse_timer", None)
        if timer is None:
            timer = self._status_render_pulse_timer = QTimer(self)
            timer.setInterval(16)
            timer.timeout.connect(self._refresh_status_render_pulse)
        if not timer.isActive():
            self._status_render_pulse_started = time.monotonic()
            timer.start()
        self._refresh_status_render_pulse()

    def _sync_dash_queue_status_chrome(self) -> bool:
        """Drive Ready cluster + left summary from the **next-to-render** job.

        True = queue owns the chrome. Digit and game line follow queue head /
        live encode — never the ClipCard or queue-row selection (that only
        updates the player-header ``In queue (N)`` plaque).
        """
        # Do not stamp a numbered queue badge over Loading N/M / search / update-check.
        if (
            getattr(self, "_clips_scan_active", False)
            or getattr(self, "_rendered_scan_active", False)
            or getattr(self, "_update_check_busy", False)
        ):
            return False
        if not self._queue_is_active():
            return False
        job = self._status_strip_context_job()
        if job is None:
            return False

        self._apply_status_strip_summary(job)

        color = render_status_color(job.status, STATUS_COLORS[JobStatus.QUEUED])
        index = int(getattr(job, "queue_index", 0) or 0) or 1
        if job.status == JobStatus.QUEUED:
            label = "Ready"
        else:
            label = STATUS_HEADER_LABELS.get(job.status, "Ready")

        # Progress strip keeps the numbered circle; Rendering/Completed icons
        # belong on label_playback_badge next to Healthy.
        self._paint_status_dot_queue_badge(index, color)

        tip = f"#{index} · {label}"
        status_label = getattr(self.ui, "label_status", None)
        if status_label is not None:
            dense = getattr(self, "_ui_density", None)
            status_font = self._footer_interface_scale().pixels(int(getattr(dense, "dash_font", 14) or 14))
            status_label.setStyleSheet(
                f"background: transparent; border: none; font-size: {status_font}px; "
                f"font-weight: bold; color: {color}; font-family: Segoe UI, Arial, sans-serif;"
            )
            full = label
            shown = self._elide_status_label_text(status_label, full)
            status_label.setText(shown)
            status_label.setToolTip(full if shown != full else tip)

        # Portable sheet strip mirrors the same queue-first Ready cluster.
        strip = getattr(self, "_portable_render_strip", None)
        if strip is not None:
            try:
                if hasattr(strip, "status_label") and strip.status_label is not None:
                    strip.status_label.setText(label)
                    strip.status_label.setStyleSheet(
                        f"color: {color}; font-size: 14px; font-weight: bold; "
                        f"font-family: {tok.FONT_APP};"
                    )
                    strip.status_label.setToolTip(tip)
                if hasattr(strip, "sync_game_header"):
                    strip.sync_game_header()
                if hasattr(strip, "sync_from_app"):
                    strip.sync_from_app()
                if hasattr(strip, "progress") and not getattr(self, "_is_rendering", False):
                    strip.progress.set_progress(0.0)
                    strip.progress.set_state("ready")
                if hasattr(strip, "pct_label") and not getattr(self, "_is_rendering", False):
                    strip.pct_label.setText("0%")
            except RuntimeError:
                self._portable_render_strip = None

        if hasattr(self.ui, "progress_render") and not getattr(self, "_is_rendering", False):
            bar = self.ui.progress_render
            if hasattr(bar, "set_progress"):
                bar.set_progress(0.0)
                if hasattr(bar, "set_state"):
                    bar.set_state("ready")
        if hasattr(self, "label_pct") and not getattr(self, "_is_rendering", False):
            self.label_pct.setText("0%")
        self._maybe_reglue_dash_after_startup_status()
        return True

    def _sync_portable_render_strip(
        self,
        text: str | None = None,
        state: str | None = None,
        percent: float | None = None,
        *,
        color: str | None = None,
    ) -> None:
        strip = getattr(self, "_portable_render_strip", None)
        if strip is None:
            return
        try:
            if text is not None and state is not None and hasattr(strip, "apply_status"):
                strip.apply_status(text, state, percent, color=color)
            elif hasattr(strip, "sync_from_app"):
                strip.sync_from_app()
            if hasattr(strip, "sync_game_header"):
                strip.sync_game_header()
        except RuntimeError:
            self._portable_render_strip = None

    def open_rendered_file(self, file_path: str) -> None:
        """Open a rendered output with the system default app."""
        try:
            if os.path.isfile(file_path):
                open_path_with_default_app(file_path)
        except OSError as exc:
            logging.warning("Could not open rendered file %s: %s", file_path, exc)

    def _queue_is_active(self) -> bool:
        """True when the queue owns Start CTA (jobs exist, scheme not left)."""
        if not (getattr(self, "render_queue", None) and len(self.render_queue) > 0):
            return False
        return not bool(getattr(self, "_queue_scheme_deferred", False))

    def _player_has_open_clip(self) -> bool:
        """True when the player is showing real media (not the idle poster).

        Steam DASH previews only set ``_preview_clip_path`` (not
        ``_active_play_media_path``, which is for flat rendered files). After
        first frame, awaiting clears — so the idle-poster check is the
        authority: queue encode may stamp a path without leaving the poster.
        """
        if hasattr(self, "_is_player_idle_placeholder"):
            try:
                if self._is_player_idle_placeholder():
                    return False
            except RuntimeError:
                return False
        if getattr(self, "_active_play_media_path", None):
            return True
        if getattr(self, "_preview_clip_path", None):
            return True
        # Mid-open: blank stack while first frame arrives (poster already left).
        if getattr(self, "_awaiting_first_frame", False):
            return True
        return False

    def _apply_player_idle_chrome(self) -> None:
        """Idle player header + center placeholder (Steempeg logo, no queue bleed)."""
        if hasattr(self, "_reset_player_placeholder_default"):
            self._reset_player_placeholder_default()
        elif hasattr(self, "place_logo") and hasattr(self, "place_text"):
            from steempeg.ui.icon_utils import apply_square_icon, app_logo_pixmap

            self.place_logo.setStyleSheet("background: transparent; border: none;")
            apply_square_icon(self.place_logo, app_logo_pixmap(80, dpr=1.0), 80)
            self.place_logo.show()
            self.place_text.setText("Please select a clip from the library")
            self.place_text.setStyleSheet(
                "color: #888888; font-size: 14px; font-weight: bold; margin-top: 15px;"
            )

        if hasattr(self, "custom_icon_label") and hasattr(self, "custom_text_label"):
            from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap
            from steempeg.ui.icon_utils import apply_square_icon
            from steempeg.ui.player_header_layout import (
                player_header_icon_px,
                set_player_header_game_text,
            )

            unknown = get_resource_path("unknown_icon.png")
            self.custom_icon_label.setStyleSheet("background: transparent; border: none;")
            hdr_px = player_header_icon_px(self)
            hdr_pix = shaped_game_icon_pixmap(QPixmap(unknown), hdr_px, ICON_SHAPE_CIRCLE)
            apply_square_icon(self.custom_icon_label, hdr_pix, hdr_px)
            set_player_header_game_text(
                self,
                "Choose a clip to preview...",
                placeholder=True,
            )
        if hasattr(self, "set_player_header_clip_controls_visible"):
            try:
                self.set_player_header_clip_controls_visible(False)
            except Exception:
                pass

    def _refresh_clip_queue_badges_safe(self) -> None:
        """Refresh ClipCard queue # circles; no-op if the mixin is absent."""
        if hasattr(self, "refresh_clip_queue_badges"):
            try:
                self.refresh_clip_queue_badges()
            except Exception:
                logging.debug("refresh_clip_queue_badges failed", exc_info=True)

    def _idle_dash_after_queue_work(self) -> bool:
        """True when dash should drop queue-job leftovers (Unknown / game line).

        While encode is live or jobs are still pending, the strip may follow the
        queue head. After the batch finishes with nothing open in the player,
        show Select-a-clip instead of a stale completed-job summary.
        """
        if self._player_has_open_clip():
            return False
        if getattr(self, "_is_rendering", False):
            return False
        if self._queue_pending_count() > 0:
            return False
        return True

    def _sync_queue_player_and_dash_chrome(self) -> None:
        """Split chrome: header = open clip; dash = Render Queue while active.

        Library diversion must not wipe the playing clip's logo / name / close /
        quality, and must not replace the Ready+#N strip with Select-a-clip.
        """
        open_clip = self._player_has_open_clip()
        # Dead / blocked export sits on the idle poster but still owns header chrome.
        bound_dead_export = bool(
            not open_clip and getattr(self, "_rendered_media_path", None)
        )

        if open_clip or bound_dead_export:
            # Header always follows the media on screen — never queue head.
            if open_clip:
                self._restore_header_from_library_selection()
            if hasattr(self, "set_player_header_clip_controls_visible"):
                try:
                    self.set_player_header_clip_controls_visible(True)
                except Exception:
                    pass
        else:
            self._apply_player_idle_chrome()

        # Dash / Ready cluster: queue-first whenever RQ owns Start (incl. diversion).
        if self._queue_is_active():
            if not self._sync_dash_queue_status_chrome():
                if not open_clip and self._idle_dash_after_queue_work():
                    if hasattr(self, "reset_bottom_summary"):
                        self.reset_bottom_summary()
        elif not open_clip:
            if hasattr(self, "reset_bottom_summary"):
                self.reset_bottom_summary()

        self._refresh_clip_queue_badges_safe()
        if hasattr(self, "update_playback_badge"):
            self.update_playback_badge()

    def _queue_drives_start_cta(self) -> bool:
        """True when Start should batch-render pending queue jobs."""
        return self._queue_is_active() and self._queue_pending_count() > 0

    def _dash_ready_queue_job(self):
        """Job for the Ready cluster digit + left summary — next to render only.

        The circle must stay on whatever will encode next (or the live encode),
        never the library / queue-card selection. Selection only drives the
        player-header ``In queue (N)`` plaque via ``_focused_queue_job_for_badge``.
        """
        if not self._queue_is_active():
            return None
        active = getattr(self, "_active_render_job", None)
        if active is not None:
            live = self.render_queue.get(getattr(active, "id", ""))
            if live is not None:
                return live
        pending = self.render_queue.next_queued()
        if pending is not None:
            return pending
        jobs = list(getattr(self.render_queue, "jobs", None) or [])
        return jobs[0] if jobs else None

    def _status_strip_context_job(self):
        """Job that owns the footer Ready strip (name/stats + numbered badge).

        Always the next-to-render / live encode job — selecting another ClipCard
        or queue row must not change the Ready # digit (that belongs on
        ``In queue (N)`` only).
        """
        return self._dash_ready_queue_job()

    def _desktop_render_settings_context_job(self):
        """Queue job targeted by the dash Render Settings button, or None for preview clip."""
        if not self._queue_is_active():
            return None
        if getattr(self, "_queue_library_preview_diversion", False):
            return None
        selected_id = getattr(self, "_selected_queue_job_id", None)
        if selected_id and getattr(self, "render_queue", None):
            selected = self.render_queue.get(selected_id)
            if selected is not None:
                return selected
        return self._status_strip_context_job()

    def _apply_bottom_summary(
        self,
        prefix: str,
        vendor_key: str | None,
        suffix: str,
        *,
        full_text: str | None = None,
    ) -> None:
        """Render the dashboard summary line with custom chevrons and encoder logo."""
        self._bottom_summary_parts = (prefix, vendor_key, suffix, full_text)
        label = getattr(self, "bottom_text_label", None)
        if label is None:
            return
        plain = full_text if full_text is not None else f"{prefix}{suffix}"
        has_sep = "  >>  " in plain
        if (vendor_key or has_sep) and hasattr(label, "set_rich_summary"):
            from steempeg.ui.icon_assets import (
                dash_chevrons_pixmap,
                dash_summary_preset_pixmap,
                encoder_vendor_pixmap,
            )

            px_size = label.font().pixelSize()
            if px_size <= 0:
                px_size = max(12, label.fontMetrics().height())
            text_color_name = label._text_color().name()
            sep_pix = (
                dash_chevrons_pixmap(
                    max(10, int(round(px_size * 0.85))),
                    color=text_color_name,
                )
                if has_sep
                else None
            )
            preset_pix = (
                dash_summary_preset_pixmap(
                    plain.split("  >>  ", 1)[1],
                    max(14, int(round(px_size * 1.05))),
                    color=text_color_name,
                )
                if has_sep
                else None
            )
            vendor_size = (
                max(16, int(round(px_size * 1.35)))
                if vendor_key == "steempeglogo"
                else max(14, int(round(px_size * 1.05)))
            )
            vendor_pix = (
                encoder_vendor_pixmap(vendor_key, vendor_size)
                if vendor_key
                else None
            )
            if (
                (vendor_pix is not None and not vendor_pix.isNull())
                or (sep_pix is not None and not sep_pix.isNull())
                or (preset_pix is not None and not preset_pix.isNull())
            ):
                label.set_rich_summary(
                    prefix,
                    vendor_pix,
                    suffix,
                    full_text=plain,
                    sep_icon=sep_pix,
                    preset_icon=preset_pix,
                )
                return
        label.setText(plain)

    def _apply_status_strip_summary(self, job) -> None:
        """Left dash line (icon + game >> preset) for the status-strip job."""
        if job is None or not hasattr(self, "bottom_text_label"):
            return
        game_name = (getattr(job, "game_name", "") or "").strip() or "Steam Clip"
        prefix, vendor_key, suffix, full_text = dash_job_summary_parts(
            game_name, getattr(job, "settings", None)
        )
        self._apply_bottom_summary(prefix, vendor_key, suffix, full_text=full_text)

        cache_dir = getattr(self, "cache_dir", "") or ""
        target_icon = resolve_job_game_icon_path(cache_dir, job)
        unknown_icon_path = get_resource_path("unknown_icon.png")
        if not target_icon or not os.path.isfile(target_icon):
            target_icon = unknown_icon_path
        from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap

        is_unknown_icon = os.path.basename(target_icon).lower() == "unknown_icon.png"
        header_shape = ICON_SHAPE_CIRCLE if is_unknown_icon else None
        if hasattr(self, "_set_bottom_summary_icon"):
            self._set_bottom_summary_icon(target_icon)
            return
        if not hasattr(self, "bottom_icon_label"):
            return
        from steempeg.ui.icon_utils import apply_square_icon

        self.bottom_icon_label.setStyleSheet("background: transparent; border: none;")
        bottom_pix = QPixmap(target_icon)
        shaped = (
            shaped_game_icon_pixmap(bottom_pix, 24, header_shape)
            if not bottom_pix.isNull()
            else None
        )
        apply_square_icon(self.bottom_icon_label, shaped, 24)

    def _restore_header_from_library_selection(self) -> None:
        """After the queue clears or Leave — fall back to Clips / Rendered selection.

        Header chrome only — never call ``update_rendered_selection`` here (that
        reloads MPV and resets playback position on tab / queue chrome sync).
        """
        preview = getattr(self, "_preview_clip_path", None)
        preview_norm = os.path.normpath(preview) if preview else ""

        # Prefer the media actually playing — table currentRow can still point at
        # a queue-highlighted card after a library preview diversion.
        if preview_norm and hasattr(self, "_resolved_rendered_meta") and os.path.isfile(
            preview_norm
        ):
            if hasattr(self, "custom_text_label"):
                from steempeg.ui.player_header_layout import set_player_header_game_text

                preview_base = os.path.basename(preview_norm)
                display_title, icon_path, _t, is_unknown, _k = self._resolved_rendered_meta(
                    preview_norm, preview_base
                )
                extra = ["Unknown"] if is_unknown else []
                from steempeg.core.rendered_media import repeat_render_info_name

                set_player_header_game_text(
                    self,
                    display_title,
                    extra=extra,
                    file_name=repeat_render_info_name(
                        os.path.splitext(preview_base)[0], display_title, preview_base
                    ),
                )
                if icon_path and hasattr(self, "_set_player_header_game_icon"):
                    self._set_player_header_game_icon(icon_path=icon_path)
            return

        if preview_norm and hasattr(self.ui, "table_clips"):
            for r in range(self.ui.table_clips.rowCount()):
                item = self.ui.table_clips.item(r, 0)
                if item and os.path.normpath(item.data(Qt.UserRole) or "") == preview_norm:
                    self._apply_header_from_table_row(r)
                    return

        if hasattr(self.ui, "table_clips"):
            row = self.ui.table_clips.currentRow()
            if row >= 0:
                self._apply_header_from_table_row(row)
                return

    def _current_preview_clip_path(self):
        """Path of the clip currently shown in the player."""
        if getattr(self, "_preview_clip_path", None):
            return self._preview_clip_path
        if hasattr(self.ui, "table_clips") and self.ui.table_clips.currentRow() >= 0:
            item = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0)
            if item:
                return item.data(Qt.UserRole)
        job_id = getattr(self, "_selected_queue_job_id", None)
        if job_id:
            job = self.render_queue.get(job_id)
            if job:
                return job.clip_path
        return None

    def _render_settings_clip_path(self):
        job = self._desktop_queue_settings_job()
        return job.clip_path if job is not None else self._current_preview_clip_path()

    def _is_export_clip_path(self, path: str | None) -> bool:
        if not path or not os.path.isdir(path):
            return False
        if hasattr(self, "_is_valid_clip_path"):
            return self._is_valid_clip_path(path)
        return True

    def _is_playable_rendered_export_path(self, path: str | None) -> bool:
        """True for an existing flat export file that is not marked Dead."""
        if not self._is_rendered_export_path(path):
            return False
        if hasattr(self, "get_rendered_health_report"):
            try:
                if self.get_rendered_health_report(path).level == health.ClipHealth.DEAD:
                    return False
            except Exception:
                pass
        return True

    def _is_export_source_path(self, path: str | None) -> bool:
        """True for either a Steam DASH clip folder or a playable rendered media file."""
        return self._is_export_clip_path(path) or self._is_playable_rendered_export_path(path)

    def _is_rendered_export_path(self, path: str | None) -> bool:
        """True for a flat finished export file (Rendered videos), not a Steam clip folder."""
        if not path:
            return False
        try:
            if not os.path.isfile(path):
                return False
        except OSError:
            return False
        ext = os.path.splitext(path)[1].lower()
        try:
            from steempeg.ui.library.rendered_library import RENDERED_ALL_EXTS

            return ext in RENDERED_ALL_EXTS
        except Exception:
            return ext in {
                ".mp4",
                ".mkv",
                ".webm",
                ".mov",
                ".avi",
                ".m4v",
                ".mp3",
                ".wav",
                ".aac",
                ".flac",
                ".m4a",
                ".ogg",
                ".opus",
            }

    def _resolve_export_clip_path(self) -> str | None:
        """Source path (Steam clip folder or playable rendered media) for single export."""
        if hasattr(self, "_is_previewing_rendered_media") and self._is_previewing_rendered_media():
            active = getattr(self, "_rendered_media_path", None) or getattr(
                self, "_preview_clip_path", None
            )
            if self._is_playable_rendered_export_path(active):
                return os.path.normpath(active)
            return None

        preview = getattr(self, "_preview_clip_path", None)
        if self._is_export_clip_path(preview):
            path = os.path.normpath(preview)
            self._last_export_clip_path = path
            return path

        saved = getattr(self, "_saved_clips_selection_path", "")
        if self._is_export_clip_path(saved):
            path = os.path.normpath(saved)
            self._last_export_clip_path = path
            return path

        if hasattr(self.ui, "table_clips") and self.ui.table_clips.currentRow() >= 0:
            item = self.ui.table_clips.item(self.ui.table_clips.currentRow(), 0)
            if item:
                path = item.data(Qt.UserRole)
                if self._is_export_clip_path(path):
                    path = os.path.normpath(path)
                    self._last_export_clip_path = path
                    return path

        job_id = getattr(self, "_selected_queue_job_id", None)
        if job_id:
            job = self.render_queue.get(job_id)
            if job and self._is_export_source_path(job.clip_path):
                path = os.path.normpath(job.clip_path)
                if self._is_export_clip_path(path):
                    self._last_export_clip_path = path
                return path

        # Sticky: keep last Steam clip after preview switches (e.g. Screenshots).
        sticky = getattr(self, "_last_export_clip_path", None)
        if self._is_export_source_path(sticky):
            return os.path.normpath(sticky)

        return None

    def _apply_header_from_table_row(self, selected_row: int) -> None:
        if selected_row < 0 or not hasattr(self.ui, "table_clips"):
            return
        game_item = self.ui.table_clips.item(selected_row, 0)
        if not game_item:
            return
        game_name = game_item.text()
        # Col 2 = ``date\\ntime``; col 3 = duration (not clock time).
        clip_date = self.ui.table_clips.item(selected_row, 2)
        clip_dur = self.ui.table_clips.item(selected_row, 3)
        date_text = clip_date.text() if clip_date else ""
        duration_text = clip_dur.text() if clip_dur else ""
        if hasattr(self, "custom_text_label"):
            from steempeg.ui.player_header_layout import (
                set_player_header_game_text,
                split_clip_date_cell,
            )

            date_part, time_part = split_clip_date_cell(date_text)
            set_player_header_game_text(
                self,
                game_name,
                date=date_part,
                time=time_part,
                duration=duration_text,
            )
        clip_path = game_item.data(Qt.UserRole)
        self._set_player_header_game_icon(clip_path=clip_path)

    def _set_player_header_game_icon(
        self,
        *,
        clip_path: str | None = None,
        icon_path: str | None = None,
    ) -> None:
        """Set custom_icon_label from disk path with Settings → Visual shape."""
        if not hasattr(self, "custom_icon_label"):
            return
        from steempeg.infra.paths import get_resource_path
        from steempeg.ui.icon_shape import ICON_SHAPE_CIRCLE, shaped_game_icon_pixmap

        path = icon_path or ""
        if not path and clip_path:
            parts = os.path.basename(str(clip_path)).split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                path = game_icon_cache_path(self.cache_dir, parts[1])
        if not path:
            path = getattr(self, "current_game_icon", "") or ""
        unknown = get_resource_path("unknown_icon.png")
        if path and os.path.isfile(path):
            self.current_game_icon = path
        if not path or not os.path.isfile(path):
            path = unknown
        is_unknown = os.path.basename(path).lower() == "unknown_icon.png"
        self.custom_icon_label.setStyleSheet("background: transparent; border: none;")
        src = QPixmap(path)
        from steempeg.ui.icon_utils import apply_square_icon
        from steempeg.ui.player_header_layout import player_header_icon_px

        icon_px = player_header_icon_px(self)
        shaped = None
        if not src.isNull():
            shape = ICON_SHAPE_CIRCLE if is_unknown else None
            shaped = shaped_game_icon_pixmap(src, icon_px, shape)
        apply_square_icon(self.custom_icon_label, shaped, icon_px)

    def _handle_clips_manager_selection_with_queue(self, clip_path: str, selected_row: int) -> None:
        """Preview from Clips Manager while queue mode is on (not Left).

        Queued card click → activate that job (queue-first chrome).
        Any other library card → play it and bind header/dash to that clip
        (Preview diversion) until Leave, Resume, or a queue card is chosen.
        """
        self._close_desktop_queue_settings()
        self._flush_current_trim_state()
        clip_path = os.path.normpath(clip_path)
        if hasattr(self, "_is_valid_clip_path") and not self._is_valid_clip_path(clip_path):
            logging.warning("Ignored invalid clip selection: %s", clip_path)
            return
        if hasattr(self, "_clear_rendered_selection_visual"):
            self._clear_rendered_selection_visual()
        self._saved_rendered_selection_path = ""
        self._rendered_media_path = None
        self._active_play_media_path = None
        if self._is_export_clip_path(clip_path):
            self._last_export_clip_path = os.path.normpath(clip_path)

        # Clip is queued (possibly N duplicates). Do NOT stamp
        # ``_preview_clip_path`` first — activate_queue_job would think the
        # clip is already playing and skip MPV (visual select, silent player).
        queue_job = self._resolve_queue_job_for_library_clip(clip_path)
        if queue_job:
            self.activate_queue_job(queue_job.id)
            return

        prev_preview = getattr(self, "_preview_clip_path", None)
        self._preview_clip_path = clip_path
        trim_restore = self._session_state_for_clip(clip_path)
        self._selected_queue_job_id = None
        self._queue_library_preview_diversion = True
        self._apply_header_from_table_row(selected_row)

        if hasattr(self, "set_player_header_clip_controls_visible"):
            self.set_player_header_clip_controls_visible(True)
        # Play first — Source Info XML / folder size must not block first frame.
        self.generate_and_play_preview(
            clip_path, trim_restore=trim_restore, remount=True
        )
        same_clip = bool(
            prev_preview
            and hasattr(self, "_norm_clip_path_key")
            and self._norm_clip_path_key(prev_preview) == self._norm_clip_path_key(clip_path)
        )
        self._schedule_quality_populate_after_open(
            clip_path, trim_restore, preserve_ui_selection=same_clip
        )
        # Selection only — never inflate Render Queue from a library click.
        self.refresh_render_queue_panel(sync_splitter=False)
        self.update_playback_badge()
        self._update_start_button_label()
        if hasattr(self, "_sync_library_mode_chrome"):
            if not getattr(self, "_render_dock_visible", False):
                self._sync_library_mode_chrome()
        if hasattr(self, "_schedule_persist_library_ui_state"):
            self._schedule_persist_library_ui_state()
        elif hasattr(self, "_persist_library_ui_state"):
            self._persist_library_ui_state()
        if not getattr(self, "_is_rendering", False):
            self.update_status_indicator("Ready", "ready")
