"""Steempeg shell theme application, player header info popup, and visual surface chrome."""
from __future__ import annotations

import os
import sys
from steempeg.ui import design_tokens as tok
from steempeg.ui.ui_theme import set_stylesheet_if_changed as _theme_style
from steempeg.ui.pro_appearance import apply_pro_appearance, playback_transport_icon
import logging
from PySide6.QtCore import Qt, QSize
from PySide6.QtWidgets import QApplication, QWidget
from steempeg.ui.widgets import AnimatedRenderBar
from steempeg.ui.shell_helpers import _PLAYBACK_BUTTONS_QSS, _is_enabled_setting, get_resource_path


class _ClipInfoBannerWidget(QWidget):
    """Rounded top hero banner with a bottom gradient melt into the popup plate."""

    def __init__(self, pixmap, fade_bg: str, height: int = 112, parent=None) -> None:
        super().__init__(parent)
        self._pixmap = pixmap
        self._fade_bg = fade_bg
        self.setFixedHeight(height)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def paintEvent(self, _event) -> None:
        if self._pixmap is None or self._pixmap.isNull():
            return
        from PySide6.QtCore import QRectF
        from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath

        w = float(self.width())
        h = float(self.height())
        if w <= 1.0 or h <= 1.0:
            return

        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        # Clip top corners to sit flush inside the 8px rounded 1px-bordered host.
        r = 7.0
        path = QPainterPath()
        path.moveTo(0.0, h)
        path.lineTo(0.0, r)
        path.quadTo(0.0, 0.0, r, 0.0)
        path.lineTo(w - r, 0.0)
        path.quadTo(w, 0.0, w, r)
        path.lineTo(w, h)
        path.closeSubpath()
        painter.setClipPath(path)

        dpr = self.devicePixelRatioF() or 1.0
        target_w = max(1, int(round(w * dpr)))
        target_h = max(1, int(round(h * dpr)))
        scaled = self._pixmap.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        scaled.setDevicePixelRatio(dpr)
        sx = (scaled.width() / dpr - w) * 0.5
        sy = max(0.0, (scaled.height() / dpr - h) * 0.35)
        painter.drawPixmap(
            QRectF(-sx, -sy, scaled.width() / dpr, scaled.height() / dpr),
            scaled,
            QRectF(scaled.rect()),
        )

        grad = QLinearGradient(0.0, h * 0.45, 0.0, h)
        top_c = QColor(self._fade_bg)
        top_c.setAlpha(0)
        mid_c = QColor(self._fade_bg)
        mid_c.setAlpha(135)
        bot_c = QColor(self._fade_bg)
        bot_c.setAlpha(255)
        grad.setColorAt(0.0, top_c)
        grad.setColorAt(0.6, mid_c)
        grad.setColorAt(1.0, bot_c)
        painter.fillRect(QRectF(0.0, h * 0.45, w, h * 0.55), grad)


class ShellThemeHeaderMixin:
    """Mixin slice extracted from ``steempeg.app.SteempegApp``."""

    def _refresh_dev_button_visibility(self) -> None:
        """Show/hide Dev entry points from cache/settings.json dev_mode.

        Title bar is stock (Desktop + Portable); footer mega-pill only when
        Desktop shell tools are explicitly moved out of the title bar.
        """
        enabled = False
        try:
            settings = self.load_user_settings() or {}
            if isinstance(settings, dict):
                enabled = _is_enabled_setting(settings.get("dev_mode", False))
        except Exception:
            enabled = False
        portable = bool(getattr(self, "_portable_shell", False))
        in_title = portable
        if not portable:
            try:
                from steempeg.ui.settings_prefs import get_desktop_shell_tools_in_title_bar

                in_title = bool(get_desktop_shell_tools_in_title_bar())
            except Exception:
                in_title = False
        theater = bool(getattr(self, "is_theater", False))
        btn_dev = getattr(getattr(self, "ui", None), "btn_dev", None)
        if btn_dev is not None:
            # Footer Dev only when tools stay in the mega-pill and docks are visible.
            btn_dev.setVisible(enabled and (not in_title) and (not theater))
        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        if tb is not None and hasattr(tb, "set_dev_button_visible"):
            tb.set_dev_button_visible(enabled and in_title)

    def _refresh_steempeg_pro_chrome(self) -> None:
        """Show/hide title-bar PRO badge from settings / STEEMPEG_PRO env."""
        try:
            from steempeg.ui.settings_prefs import resolve_steempeg_pro

            settings = self.load_user_settings() or {}
            enabled = resolve_steempeg_pro(settings)
        except Exception:
            settings = {}
            enabled = False
        self._steempeg_pro_enabled = enabled
        accents_changed, logo_changed = apply_pro_appearance(enabled, settings)
        if logo_changed:
            from steempeg.ui.icon_utils import refresh_app_logos

            tray = getattr(self, "_tray", None)
            tray_icon = getattr(tray, "_icon", None)
            icon = refresh_app_logos(self.ui)
            if tray_icon is not None:
                tray_icon.setIcon(icon)
            act_open = getattr(tray, "_act_open", None)
            if act_open is not None:
                act_open.setIcon(icon)
        if accents_changed:
            self._refresh_playback_artwork()
            queue = getattr(self, "render_queue_panel", None)
            for chrome in (getattr(self, "card_size_chrome", None), getattr(queue, "_view_chrome", None)):
                if chrome is not None:
                    chrome.sync_styles_from_mode()
            for player in (getattr(self, "_express_players", None) or {}).values():
                player.refresh_playback_artwork()
            if hasattr(self, "refresh_render_queue_panel"):
                self.refresh_render_queue_panel()
            if hasattr(self, "update_playback_badge"):
                self.update_playback_badge()
            if hasattr(self, "_sync_library_selection_jumps"):
                self._sync_library_selection_jumps(theme=True)
        tb = getattr(getattr(self, "ui", None), "title_bar", None)
        if tb is None:
            tb = getattr(self, "title_bar", None)
        if tb is not None and hasattr(tb, "set_pro_enabled"):
            tb.set_pro_enabled(enabled)
        if hasattr(getattr(self, "ui", None), "pro_encoding_box"):
            self._refresh_pro_encoding_controls()
            if hasattr(self, "fit_settings_tab_to_page"):
                self.fit_settings_tab_to_page()
            if hasattr(self, "update_final_setup"):
                self.update_final_setup()

    def _refresh_pro_encoding_controls(self, *_args) -> None:
        from steempeg.ui.render_pro_controls import refresh_pro_controls

        refresh_pro_controls(self)

    def _refresh_playback_artwork(self) -> None:
        for asset in ("icon_play.png", "icon_pause.png"):
            playback_transport_icon(asset)
        self._sync_play_button_icon()
        for name, asset in (("btn_skip_back", "less15.png"), ("btn_skip_forward", "more15.png")):
            button = getattr(self.ui, name, None)
            if button is not None:
                button.setIcon(playback_transport_icon(asset))

    def _wire_pro_encoding_controls(self) -> None:
        from steempeg.ui.render_pro_controls import remember_quality_choice

        ui = self.ui
        if not hasattr(ui, "pro_encoding_box"):
            return

        def _rate_changed(*_):
            self._refresh_pro_encoding_controls()
            self.update_final_setup()

        def _quality_changed(*_):
            remember_quality_choice(self)
            self.update_final_setup()

        ui.combo_rate_control.currentIndexChanged.connect(_rate_changed)
        ui.combo_pro_quality.currentIndexChanged.connect(_quality_changed)
        ui.check_pro_two_pass.toggled.connect(lambda *_: self.update_final_setup())
        ui.check_pro_ten_bit.toggled.connect(lambda *_: self.update_final_setup())
        if hasattr(ui, "check_pro_deep_verify"):
            ui.check_pro_deep_verify.toggled.connect(lambda *_: self.update_final_setup())
        ui.combo_pro_preset.currentIndexChanged.connect(_rate_changed)
        ui.combo_pro_tune.currentIndexChanged.connect(lambda *_: self.update_final_setup())
        ui.combo_pro_keyint.currentIndexChanged.connect(lambda *_: self.update_final_setup())
        self._refresh_pro_encoding_controls()

    def _apply_playback_button_styles(self):
        """Playback buttons live under HudFrame; style them directly (not via right_panel)."""
        if not hasattr(self.ui, "btn_play"):
            return
        from PySide6.QtWidgets import QSizePolicy
        from steempeg.ui.design_tokens import with_tooltip_style
        from steempeg.ui.widgets.press_feedback import install_press_feedback

        tip_qss = with_tooltip_style(_PLAYBACK_BUTTONS_QSS)
        for btn in (self.ui.btn_play, self.ui.btn_skip_back, self.ui.btn_skip_forward):
            btn.setFlat(True)
            btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            _theme_style(btn, tip_qss)
            install_press_feedback(btn)
        self.ui.btn_skip_back.setMinimumSize(40, 48)
        self.ui.btn_skip_back.setMaximumSize(40, 48)
        self.ui.btn_skip_forward.setMinimumSize(40, 48)
        self.ui.btn_skip_forward.setMaximumSize(40, 48)
        self.ui.btn_play.setMinimumSize(80, 48)
        self.ui.btn_play.setMaximumSize(80, 48)
        self.ui.btn_play.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)

    def _install_animated_render_bar(self, parent=None):
        """Swap designer QProgressBar for AnimatedRenderBar (safe to call more than once)."""
        if not hasattr(self.ui, 'progress_render'):
            return self.ui.progress_render if hasattr(self.ui, 'progress_render') else None
        bar = self.ui.progress_render
        if isinstance(bar, AnimatedRenderBar):
            if parent is not None:
                bar.setParent(parent)
            return bar

        old = bar
        bar = AnimatedRenderBar(parent or old.parentWidget(), render_dashboard=True)
        bar.setObjectName("progress_render")
        old_parent = old.parentWidget()
        layout = old_parent.layout() if old_parent else None
        if layout is not None:
            idx = layout.indexOf(old)
            if idx >= 0:
                layout.removeWidget(old)
                layout.insertWidget(idx, bar)
        old.hide()
        old.deleteLater()
        self.ui.progress_render = bar
        return bar

    def _strip_stock_frame_status_chrome(self, frame) -> None:
        """Leave only ``render_dashboard`` inside stock ``frame_status``.

        Buttons / progress / status are reparented into the monolith, but the
        designer rows (old green Ready, empty progress row) stayed above the
        card and read as a second Ready / sunken chrome on cold start.
        """
        if frame is None:
            return
        dash = getattr(self, "render_dashboard", None)
        if dash is None:
            return
        lay = frame.layout()
        if lay is None:
            return
        kept = []
        while lay.count():
            item = lay.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is dash:
                kept.append(w)
                continue
            if w is not None:
                try:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
                except RuntimeError:
                    pass
            nested = item.layout()
            if nested is not None:
                self._clear_layout_widgets(nested, keep=dash)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        for w in kept:
            lay.addWidget(w)
        if lay.indexOf(dash) < 0:
            lay.addWidget(dash)

    def _clear_layout_widgets(self, layout, *, keep=None) -> None:
        if layout is None:
            return
        while layout.count():
            item = layout.takeAt(0)
            if item is None:
                continue
            w = item.widget()
            if w is not None and w is not keep:
                try:
                    w.hide()
                    w.setParent(None)
                    w.deleteLater()
                except RuntimeError:
                    pass
            nested = item.layout()
            if nested is not None:
                self._clear_layout_widgets(nested, keep=keep)

    def _card_hover_preview_controller(self):
        """Lazily create the shared ClipCard hover-to-play preview controller."""
        controller = getattr(self, "_card_hover_preview", None)
        if controller is None:
            from steempeg.ui.library.card_hover_preview import CardHoverPreviewController

            controller = CardHoverPreviewController(self)
            self._card_hover_preview = controller
        return controller

    def stop_clip_card_hover_preview(self) -> None:
        """Stop any pending or active ClipCard hover-to-play preview."""
        controller = getattr(self, "_card_hover_preview", None)
        if controller is not None:
            controller.stop_all()

    def _on_app_state_stop_card_preview(self, state) -> None:
        if state != Qt.ApplicationState.ApplicationActive:
            self.stop_clip_card_hover_preview()

    def set_player_header_clip_controls_visible(self, visible: bool) -> None:
        """Show divider + close chip when a clip is open in the player."""
        for widget in (
            getattr(self, "player_header_divider", None),
            getattr(self, "player_header_actions", None),
        ):
            if widget is not None:
                widget.setVisible(bool(visible))
        self._player_header_zoom_visible = bool(visible)
        zoom_host = getattr(self, "player_header_zoom", None)
        if zoom_host is not None:
            zoom_host.setVisible(bool(visible))
        # Preview quality is for Steam/DASH clips only — finished exports have no
        # adaptive streams to pick, so hide the gear on Rendered videos playback.
        btn_q = getattr(self, "btn_preview_settings", None)
        if btn_q is not None:
            show_q = bool(visible)
            if show_q and hasattr(self, "_is_previewing_rendered_media"):
                try:
                    show_q = not bool(self._is_previewing_rendered_media())
                except Exception:
                    show_q = True
            btn_q.setVisible(show_q)
        self.refresh_player_header_info(has_clip=bool(visible))
        # Steam-like: keep ``|`` / title at bar midpoint when the right dock
        # appears or disappears (Healthy / gear / close).
        try:
            from steempeg.ui.player_header_layout import (
                ensure_header_center_sync,
                sync_header_center_mirror,
            )

            ensure_header_center_sync(self)
            sync_header_center_mirror(self)
        except Exception:
            pass

    def sync_marker_settings_button_visible(self) -> None:
        """Empty clip → Markers pin only; gear grows in once there is ≥1 pin."""
        btn = getattr(self, "btn_marker_settings", None)
        if btn is None:
            return
        canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
        has_markers = bool(getattr(canvas, "markers", None)) if canvas is not None else False
        animating = getattr(btn, "_footer_chip_anim", None) is not None
        if not animating:
            if has_markers and btn.isVisible() and btn.width() >= 32:
                return
            if not has_markers and not btn.isVisible():
                return

        add = getattr(self, "btn_add_marker", None)
        target_w = 40
        if add is not None:
            try:
                aw = int(add.width() or 40)
                ah = int(add.height() or aw)
                target_w = max(24, min(aw, ah))
                btn.setFixedHeight(target_w)
            except RuntimeError:
                target_w = 40

        from steempeg.ui.player.controls.footer_pill_anim import animate_chip_in_pill

        def _after_chip() -> None:
            try:
                from steempeg.ui.player.controls.adaptive_trim_tools import (
                    sync_trim_tools_placement,
                )

                sync_trim_tools_placement(self)
            except Exception:
                pass

        animate_chip_in_pill(
            btn,
            getattr(self, "marker_pill", None),
            show=has_markers,
            target_w=target_w,
            on_finished=_after_chip,
        )
        _after_chip()

    def _source_info_tooltip_text(self) -> str:
        """Build clip facts from Source Info labels / header meta (hover + click popup)."""
        from steempeg.ui.player_header_layout import (
            join_clip_date_time,
            plain_header_title,
        )

        ui = getattr(self, "ui", None)
        if ui is None:
            return "No clip selected"

        lines: list[str] = []
        meta = getattr(self, "_player_header_meta", None) or {}
        title = str(meta.get("title") or "").strip()
        if not title or meta.get("placeholder"):
            name_lbl = getattr(self, "custom_text_label", None)
            if name_lbl is not None:
                title = plain_header_title(name_lbl.text() or "")
        if title and "select a clip" not in title.lower():
            lines.append(title)
        file_name = str(meta.get("file_name") or "").strip()
        if file_name and file_name != title:
            lines.append(file_name)

        datetime_line = join_clip_date_time(
            str(meta.get("date") or ""),
            str(meta.get("time") or ""),
        )
        if datetime_line:
            lines.append(f"Date: {datetime_line}")
        dur_meta = str(meta.get("duration") or "").strip()
        if dur_meta and dur_meta not in ("-", "—"):
            if dur_meta.lower().startswith("time:"):
                dur_meta = dur_meta.split(":", 1)[1].strip()
            if dur_meta:
                lines.append(f"Duration: {dur_meta}")
        for part in meta.get("extra") or ():
            p = str(part or "").strip()
            if p:
                lines.append(p)

        specs = (
            ("Resolution", "orig_res_label"),
            ("Video Bitrate", "label_vbitrate"),
            ("Audio Bitrate", "label_abitrate"),
            ("Duration", "label_duration"),
            ("FPS", "label_fps"),
            ("Size", "label_size"),
        )
        # Skip the game-title line (index 0): titles may contain ``:`` and must
        # not pollute caption dedupe (e.g. "Hatsune Miku: Project DIVA…").
        seen_caps = {
            ln.split(":", 1)[0].strip().lower()
            for ln in lines[1:]
            if ":" in ln
        }
        for caption, attr in specs:
            if caption.lower() in seen_caps:
                continue
            lbl = getattr(ui, attr, None)
            if lbl is None or not hasattr(lbl, "text"):
                continue
            val = (lbl.text() or "").strip()
            if not val or val in ("-", "—"):
                continue
            # label_duration is ``Time: 3m`` — normalize to Duration for the tip.
            if attr == "label_duration" and val.lower().startswith("time:"):
                val = val.split(":", 1)[1].strip()
                if not val or val in ("-", "—"):
                    continue
                lines.append(f"Duration: {val}")
                seen_caps.add("duration")
                continue
            # Strip ``Label:`` prefixes from Source Info widgets.
            for prefix in (
                "Original resolution:",
                "Original Resolution:",
                "Video Bitrate:",
                "Audio Bitrate:",
                "FPS:",
                "Size:",
                "Time:",
            ):
                if val.lower().startswith(prefix.lower()):
                    val = val[len(prefix):].strip()
                    break
            if not val or val in ("-", "—"):
                continue
            lines.append(f"{caption}: {val}")
            seen_caps.add(caption.lower())

        src = getattr(ui, "source_label", None)
        paths: list[str] = []
        if src is not None:
            try:
                from PySide6.QtWidgets import QLabel, QLineEdit

                for field in src.findChildren(QLineEdit):
                    t = (field.text() or "").strip()
                    if t:
                        paths.append(t)
                if not paths:
                    for field in src.findChildren(QLabel):
                        t = (field.text() or "").strip()
                        if not t or t.lower().rstrip(":") == "source":
                            continue
                        paths.append(t)
            except RuntimeError:
                paths = []
            if not paths and hasattr(src, "text"):
                raw = (src.text() or "").strip()
                if raw and raw.lower() not in ("source:", "source: -", "source:-"):
                    if raw.lower().startswith("source:"):
                        raw = raw.split(":", 1)[1].strip()
                    if raw and raw not in ("-", "—"):
                        paths.append(raw)
        if paths:
            lines.append("Source:")
            lines.extend(paths)

        return "\n".join(lines) if lines else "No clip selected"

    def _resolve_clip_info_app_id(self, lines: list[str]) -> str:
        """Best-effort Steam AppID for the clip shown in Clip info."""
        candidates: list[str] = []
        for attr in ("current_clip_path", "_preview_clip_path"):
            val = getattr(self, attr, None)
            if val:
                candidates.append(str(val))
        if hasattr(self, "_current_header_clip_path"):
            try:
                hdr = self._current_header_clip_path()
                if hdr:
                    candidates.append(str(hdr))
            except Exception:
                pass
        in_src = False
        for ln in lines:
            if in_src:
                candidates.append(ln.strip())
            elif ln.strip() == "Source:":
                in_src = True

        for path in candidates:
            parts = os.path.basename(path).split("_")
            if len(parts) >= 2 and parts[1].isdigit():
                return parts[1]

        icon_path = getattr(self, "current_game_icon", "") or ""
        if icon_path:
            stem = os.path.splitext(os.path.basename(str(icon_path)))[0]
            if stem.isdigit():
                return stem
        return ""

    def show_player_header_clip_info_popup(self) -> None:
        """Lightweight popup with quick clip params, anchored under the playinfo chip."""
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QFont, QPixmap
        from PySide6.QtWidgets import (
            QHBoxLayout,
            QLabel,
            QMenu,
            QToolTip,
            QVBoxLayout,
            QWidget,
            QWidgetAction,
        )

        from steempeg.ui import design_tokens as tok
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.icon_shape import shaped_game_icon_pixmap

        btn = getattr(self, "btn_player_header_info", None)
        if btn is None or not btn.isEnabled():
            return

        text = self._source_info_tooltip_text()
        if not text or text == "No clip selected":
            return

        existing = getattr(self, "_clip_info_popup", None)
        if existing is not None:
            try:
                if existing.isVisible():
                    existing.close()
                    self._clip_info_popup = None
                    return
            except RuntimeError:
                self._clip_info_popup = None

        QToolTip.hideText()

        menu = QMenu(btn)
        self._clip_info_popup = menu
        menu.setObjectName("clipInfoPopup")
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        menu.setStyleSheet(ut.clip_info_popup_stylesheet())
        info_bg, _, info_value_fg, info_muted_fg = ut.clip_info_popup_colors()
        raw_lines = [ln for ln in text.split("\n") if ln.strip()]

        from steempeg.core import games

        banner_pix = QPixmap()
        app_id = self._resolve_clip_info_app_id(raw_lines)
        if app_id:
            cache_dir = getattr(self, "cache_dir", "") or ""
            banner_path = games.game_banner_cache_path(cache_dir, app_id) if cache_dir else ""
            if not banner_path or not os.path.isfile(banner_path):
                banner_path = games.find_local_steam_banner(app_id) or ""
            if banner_path and os.path.isfile(banner_path):
                banner_pix = QPixmap(banner_path)

        host = QWidget()
        host.setObjectName("clipInfoPopupHost")
        host.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        host.setStyleSheet(ut.clip_info_popup_host_stylesheet())
        host.setMinimumWidth(348)
        outer_lay = QVBoxLayout(host)
        outer_lay.setContentsMargins(1, 1, 1, 1)
        outer_lay.setSpacing(0)

        has_banner = not banner_pix.isNull()
        if has_banner:
            outer_lay.addWidget(_ClipInfoBannerWidget(banner_pix, info_bg, height=112, parent=host))

        body = QWidget(host)
        body.setStyleSheet("background: transparent; border: none;")
        lay = QVBoxLayout(body)
        if has_banner:
            lay.setContentsMargins(13, 8, 13, 11)
        else:
            lay.setContentsMargins(13, 11, 13, 11)
        # Same rhythm as Original preset warning: 8px between title and body.
        lay.setSpacing(8)
        outer_lay.addWidget(body)

        from steempeg.ui.player_header_layout import (
            player_header_font_px,
            player_header_title_qfont,
        )
        # Same face as the player-header game name (Hatsune Miku title).
        heading_font = player_header_title_qfont(player_header_font_px(self))
        heading_qss = (
            f"color: #ffffff; font-weight: 700; font-size: {heading_font.pixelSize()}px;"
            f" font-family: {tok.FONT_APP}; background: transparent;"
        )
        # Same circle+triangle glyph as the header chip that opens this popup.
        from steempeg.ui.icon_assets import playinfo_icon

        _HEADING_ICON = max(16, min(22, int(heading_font.pixelSize())))
        heading_row = QHBoxLayout()
        heading_row.setContentsMargins(0, 0, 0, 0)
        heading_row.setSpacing(8)
        heading_icon = QLabel()
        heading_icon.setFixedSize(_HEADING_ICON, _HEADING_ICON)
        heading_icon.setStyleSheet("background: transparent; border: none;")
        heading_icon.setPixmap(playinfo_icon(_HEADING_ICON).pixmap(_HEADING_ICON, _HEADING_ICON))
        heading_row.addWidget(heading_icon, 0, Qt.AlignmentFlag.AlignVCenter)
        heading = QLabel("Clip info")
        heading.setFont(heading_font)
        heading.setStyleSheet(heading_qss)
        heading_row.addWidget(heading, 0, Qt.AlignmentFlag.AlignVCenter)
        heading_row.addStretch(1)
        lay.addLayout(heading_row)

        lines = [ln for ln in text.split("\n") if ln.strip()]
        # Resolve game title from header meta — never via colon-split of tip lines.
        meta = getattr(self, "_player_header_meta", None) or {}
        title_line = str(meta.get("title") or "").strip()
        if not title_line or meta.get("placeholder"):
            name_lbl = getattr(self, "custom_text_label", None)
            if name_lbl is not None:
                from steempeg.ui.player_header_layout import plain_header_title

                title_line = plain_header_title(name_lbl.text() or "")
        if title_line and "select a clip" in title_line.lower():
            title_line = ""
        # Tip text still starts with the title when present — drop it so it is
        # not re-parsed as a fake Label/value row.
        _META_CAPS = {
            "date",
            "duration",
            "resolution",
            "video bitrate",
            "audio bitrate",
            "fps",
            "size",
        }
        if title_line and lines and lines[0] == title_line:
            lines = lines[1:]
        elif title_line and lines:
            # Tip title may differ slightly from meta; drop non-meta first line
            # so a colon-bearing name is never shown again as a field row.
            first = lines[0]
            cap0 = (
                first.split(":", 1)[0].strip().lower() if ":" in first else ""
            )
            if cap0 not in _META_CAPS and first.strip() != "Source:" and cap0 != "source":
                lines = lines[1:]
        elif not title_line and lines:
            first = lines[0]
            cap0 = (
                first.split(":", 1)[0].strip().lower() if ":" in first else ""
            )
            if ":" not in first or (cap0 and cap0 not in _META_CAPS and cap0 != "source"):
                title_line = lines.pop(0)

        rows: list[tuple[str, str]] = []
        source_paths: list[str] = []
        in_source = False
        for line in lines:
            if in_source:
                source_paths.append(line)
                continue
            if line.strip() == "Source:":
                in_source = True
                continue
            if ":" in line:
                cap, val = line.split(":", 1)
                cap_s, val_s = cap.strip(), val.strip()
                if cap_s.lower() in _META_CAPS:
                    rows.append((cap_s, val_s))
                else:
                    rows.append(("", line.strip()))
            else:
                rows.append(("", line.strip()))

        if title_line:
            _ICON_SZ = 24
            title_row = QHBoxLayout()
            title_row.setContentsMargins(0, 0, 0, 0)
            title_row.setSpacing(8)

            from steempeg.ui.icon_utils import apply_square_icon

            icon_lbl = QLabel()
            icon_lbl.setStyleSheet("background: transparent; border: none;")
            src_pix = QPixmap()
            icon_path = getattr(self, "current_game_icon", "") or ""
            if icon_path and os.path.isfile(icon_path):
                src_pix = QPixmap(icon_path)
            if src_pix.isNull():
                header_icon = getattr(self, "custom_icon_label", None)
                if header_icon is not None:
                    try:
                        hdr = header_icon.pixmap()
                        if hdr is not None and not hdr.isNull():
                            src_pix = hdr
                    except RuntimeError:
                        pass
            if src_pix.isNull():
                unknown = get_resource_path("unknown_icon.png")
                if unknown and os.path.isfile(unknown):
                    src_pix = QPixmap(unknown)
            shaped = (
                shaped_game_icon_pixmap(src_pix, _ICON_SZ)
                if not src_pix.isNull()
                else None
            )
            apply_square_icon(icon_lbl, shaped, _ICON_SZ)
            title_row.addWidget(icon_lbl, 0, Qt.AlignmentFlag.AlignVCenter)

            name = QLabel(title_line)
            name.setWordWrap(True)
            name.setFont(heading_font)
            name.setStyleSheet(heading_qss)
            title_row.addWidget(name, 1)
            lay.addLayout(title_row)

        for cap, val in rows:
            if not val and not cap:
                continue
            row = QHBoxLayout()
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(10)
            if cap:
                cap_lbl = QLabel(f"{cap}:")
                # Export Settings Final Render Details keys (Clip time / Quality / Bitrate).
                cap_lbl.setStyleSheet(
                    f"color: {info_muted_fg}; background: transparent; "
                    f"font-size: 13px; font-family: {tok.FONT_APP};"
                )
                cap_lbl.setMinimumWidth(96)
                row.addWidget(cap_lbl, 0)
            val_lbl = QLabel(val)
            val_lbl.setWordWrap(True)
            val_lbl.setStyleSheet(
                f"color: {info_value_fg}; font-size: 11px;"
                f" font-family: {tok.FONT_APP}; background: transparent;"
            )
            row.addWidget(val_lbl, 1)
            lay.addLayout(row)

        if source_paths:
            src_cap = QLabel("Source:")
            src_cap.setStyleSheet(
                f"color: {info_muted_fg}; background: transparent; "
                f"font-size: 13px; font-family: {tok.FONT_APP};"
            )
            lay.addWidget(src_cap)
            path_font = QFont("Cascadia Mono")
            if not path_font.exactMatch():
                path_font = QFont("Consolas")
            if not path_font.exactMatch():
                path_font = QFont("Courier New")
            path_font.setStyleHint(QFont.StyleHint.Monospace)
            path_font.setFixedPitch(True)
            path_font.setPointSize(9)
            for path in source_paths:
                path_lbl = QLabel(path)
                path_lbl.setWordWrap(True)
                path_lbl.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse
                )
                path_lbl.setFixedWidth(320)
                path_lbl.setFont(path_font)
                path_lbl.setStyleSheet(
                    f"color: {info_muted_fg}; background: transparent;"
                )
                lay.addWidget(path_lbl)

        act = QWidgetAction(menu)
        act.setDefaultWidget(host)
        menu.addAction(act)

        def _clear_ref(*_args):
            if getattr(self, "_clip_info_popup", None) is menu:
                self._clip_info_popup = None

        menu.aboutToHide.connect(_clear_ref)
        menu.exec(btn.mapToGlobal(QPoint(0, btn.height() + 4)))

    def refresh_player_header_info(self, *, has_clip: bool | None = None) -> None:
        """Show/hide the header Clip info chip and refresh its tooltip.

        When no clip is selected the chip is hidden entirely (not merely
        disabled) so the empty header is only the placeholder text.
        """
        btn = getattr(self, "btn_player_header_info", None)
        if btn is None:
            return
        if has_clip is None:
            actions = getattr(self, "player_header_actions", None)
            has_clip = bool(actions is not None and actions.isVisible())
        tip = self._source_info_tooltip_text() if has_clip else "No clip selected"
        idle = getattr(self, "_player_header_info_icon_idle", None)
        if not has_clip or tip == "No clip selected":
            btn.hide()
            btn.setEnabled(False)
            btn.setToolTip("No clip selected")
            if idle is not None:
                btn.setIcon(idle)
        else:
            btn.show()
            btn.setEnabled(True)
            btn.setToolTip(tip)
            if idle is not None and not btn.underMouse():
                btn.setIcon(idle)

    def refresh_player_header_layout(self, layout: str | None = None) -> None:
        """Apply Settings → Visual header layout (spacers + title meta) without restart."""
        from steempeg.ui.player_header_layout import (
            apply_player_header_layout,
            refresh_player_header_text,
            set_header_layout,
        )

        if layout is not None:
            set_header_layout(layout)
        apply_player_header_layout(self)
        refresh_player_header_text(self)
        self.refresh_player_header_info()

    def refresh_player_header_size(self, size: str | None = None) -> str:
        """Apply Settings → Visual player header S/M/L without restart."""
        from steempeg.ui.player_header_layout import apply_player_header_density
        from steempeg.ui.player_header_size import (
            get_player_header_size,
            set_player_header_size,
        )

        if size is not None:
            set_player_header_size(size)
        applied = get_player_header_size()
        dense = getattr(self, "_ui_density_player", None) or getattr(
            self, "_ui_density", None
        )
        try:
            apply_player_header_density(self, dense)
        except Exception:
            logging.exception("Player header size apply failed for %s", applied)
        # Portable queue chips re-read sized density for height / icon.
        try:
            from steempeg.ui.portable import chrome as portable_chrome

            if getattr(self, "btn_portable_add_clip", None) is not None:
                portable_chrome.refresh_portable_header_size(self)
        except Exception:
            pass
        return applied

    def refresh_player_layout_mode(self, mode: str | None = None) -> str:
        """Apply Settings → Visual player layout (Reunited / Fractured) without restart."""
        from steempeg.ui.layout_defaults import apply_player_layout_mode
        from steempeg.ui.player_layout import get_player_layout, set_player_layout

        if mode is not None:
            set_player_layout(mode)
        try:
            return apply_player_layout_mode(self, get_player_layout())
        except Exception:
            logging.exception("Player layout apply failed for %s", get_player_layout())
            return get_player_layout()

    def refresh_player_outline_mode(self, mode: str | None = None) -> str:
        """Apply Settings → Visual player outline without restart."""
        from steempeg.ui.layout_defaults import apply_player_layout_mode
        from steempeg.ui.player_outline import get_player_outline, set_player_outline

        if mode is not None:
            set_player_outline(mode)
        try:
            apply_player_layout_mode(self)
        except Exception:
            logging.exception("Player outline apply failed for %s", get_player_outline())
        return get_player_outline()

    def refresh_timeline_strip_size(self, size: str | None = None) -> str:
        """Apply Settings → Visual timeline strip S/M/L without restart."""
        from steempeg.ui.timeline_strip_size import (
            get_timeline_strip_size,
            set_timeline_strip_size,
        )

        if size is not None:
            set_timeline_strip_size(size)
        applied = get_timeline_strip_size()
        timeline = getattr(self, "custom_timeline", None)
        if timeline is not None and hasattr(timeline, "apply_strip_size"):
            try:
                timeline.apply_strip_size(applied)
            except Exception:
                logging.exception("Timeline strip size apply failed for %s", applied)
        return applied

    def refresh_markers_on_strip(self, enabled: bool | None = None) -> bool:
        """Apply Settings → Visual markers-on-strip overlay without restart."""
        from steempeg.ui.settings_prefs import (
            current_markers_on_strip,
            set_markers_on_strip,
        )

        if enabled is not None:
            set_markers_on_strip(enabled)
        applied = current_markers_on_strip()
        timeline = getattr(self, "custom_timeline", None)
        if timeline is not None and hasattr(timeline, "apply_strip_size"):
            try:
                # Re-apply metrics so TRACK_Y / canvas height follow the overlay flag.
                timeline.apply_strip_size()
            except Exception:
                logging.exception("Markers-on-strip apply failed for %s", applied)
        return applied

    def refresh_player_boost_ceilings(
        self,
        volume: int | None = None,
        speed: int | None = None,
    ) -> tuple[int, int]:
        """Apply Settings → Visual volume/speed boost ceilings without restart."""
        from steempeg.ui.player_boost import (
            get_speed_boost_ceiling,
            get_volume_boost_ceiling,
            set_speed_boost_ceiling,
            set_volume_boost_ceiling,
        )

        if volume is not None:
            set_volume_boost_ceiling(volume)
        if speed is not None:
            set_speed_boost_ceiling(speed)
        applied_vol = get_volume_boost_ceiling()
        applied_spd = get_speed_boost_ceiling()
        vol = getattr(self, "volume_control", None)
        if vol is not None and hasattr(vol, "apply_volume_ceiling"):
            try:
                vol.apply_volume_ceiling(applied_vol)
                # Re-push to mpv so a live ceiling change (or clamp) takes effect.
                if hasattr(self, "set_vlc_volume"):
                    self.set_vlc_volume(vol.slider.value())
            except Exception:
                logging.exception(
                    "Volume boost ceiling apply failed for %s", applied_vol
                )
        spd = getattr(self, "speed_control", None)
        if spd is not None and hasattr(spd, "apply_speed_ceiling"):
            try:
                spd.apply_speed_ceiling(applied_spd)
                if hasattr(self, "set_vlc_speed"):
                    self.set_vlc_speed(spd.slider.value())
            except Exception:
                logging.exception(
                    "Speed boost ceiling apply failed for %s", applied_spd
                )
        return applied_vol, applied_spd

    def _current_app_bg(self) -> str:
        """Background color for the current chrome theme."""
        from steempeg.ui import design_tokens as tok
        from steempeg.ui import ui_theme as ut

        if getattr(self, "_ui_theme_applied", False):
            return ut.chrome_colors_for_active()["app_bg"]
        return tok.chrome_theme_colors(getattr(self, "_chrome_theme", "default"))["app_bg"]

    def _shell_stylesheet(self, bg_color: str) -> str:
        """Window stylesheet: dialog background (+ tip chrome mirrored for safety)."""
        from steempeg.ui import design_tokens as tok

        return f"""
            QDialog#Dialog, QWidget#Dialog {{ background-color: {bg_color}; }}

            {tok.STYLE_TOOLTIP}
        """

    def apply_ui_theme(self, name: str, persist: bool = True, *, preview: bool = False) -> None:
        """Switch Default / TrueDark / TrueDark OLED — tokens + shell surfaces."""
        from PySide6.QtGui import QColor, QPalette
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.design_tokens import apply_app_tooltip_style

        name = ut.normalize_ui_theme(name)
        ut.apply_palette(name)
        self._ui_theme = name
        self._ui_theme_applied = True
        setattr(self.ui, "_ui_theme_applied", True)

        if name == ut.UI_THEME_DEFAULT:
            from steempeg.ui import design_tokens as tok

            self._chrome_theme = tok.DEFAULT_CHROME_THEME

        colors = ut.chrome_colors_for_active()
        app_bg = colors["app_bg"]
        bar_bg = colors["title_bar"]

        for attr, obj_name in (
            ("_custom_chrome_shell", "appShell"),
            ("_custom_content_wrap", "appContent"),
        ):
            widget = getattr(self.ui, attr, None)
            if widget is not None:
                _theme_style(widget, f"QWidget#{obj_name} {{ background-color: {app_bg}; }}")

        title_bar = getattr(self.ui, "title_bar", None)
        if title_bar is not None and hasattr(title_bar, "set_bar_color"):
            title_bar.set_bar_color(bar_bg)

        if sys.platform == "win32":
            from steempeg.ui.window_chrome import refresh_dwm_chrome

            refresh_dwm_chrome(self.ui)

        self._apply_dark_shell()
        self._refresh_ui_theme_surfaces(preview=preview)
        # App-level tip chrome (and palette ToolTipBase/Text) — also during live preview.
        try:
            apply_app_tooltip_style()
        except Exception:
            pass

        if preview:
            return

        from steempeg.ui.ui_density import COMFORT

        dense = getattr(self, "_ui_density", None) or COMFORT
        # Re-apply density chrome so footer composites, neo nav, queue, and render
        # panel combos pick up the new theme (Default stock QSS vs TrueDark tokens).
        self._apply_ui_density(dense)
        try:
            from steempeg.ui.layout_defaults import apply_player_layout_mode

            apply_player_layout_mode(self)
        except Exception:
            pass

        palette = self.ui.palette()
        palette.setColor(QPalette.ColorRole.Window, QColor(app_bg))
        self.ui.setPalette(palette)
        _theme_style(self.ui, self._shell_stylesheet(app_bg))
        try:
            apply_app_tooltip_style()
        except Exception:
            pass

        if persist:
            self.save_user_settings(ut.KEY_UI_THEME, name)

    @staticmethod
    def _fmt_dash_btn(
        template: str, *, font: int = 12, radius: int = 8, pad: str = "6px 14px"
    ) -> str:
        # Replace <<FONT>> before .format — raw placeholder makes Qt drop the whole QSS.
        return template.replace("<<FONT>>", tok.FONT_APP).format(
            font=font, radius=radius, pad=pad
        )

    def _dash_button_metrics(self, dense):
        px = self._footer_interface_scale().pixels
        vertical, horizontal = (1, 8) if dense.compact else (6, 14)
        height = px(dense.dash_btn_h)
        return height, px(dense.dash_font), height // 2, f"{px(vertical)}px {px(horizontal)}px"

    def _refresh_dash_secondary_button_styles(self, dense) -> None:
        """Logs + Leave (non-deferred) — secondary button family in dark themes."""
        from steempeg.ui import ui_theme as ut

        height, font, radius, pad = self._dash_button_metrics(dense)

        btn_logs = getattr(self.ui, "btn_logs", None)
        if btn_logs is not None:
            btn_logs.setMinimumSize(0, 0)
            btn_logs.setFixedHeight(height)
            if ut.get_ui_theme() != ut.UI_THEME_DEFAULT:
                _theme_style(
                    btn_logs,
                    ut.dash_secondary_button_stylesheet(font=font, radius=radius, pad=pad)
                )
            else:
                template = getattr(self, "_dash_btn_style_logs", None)
                if template:
                    _theme_style(
                        btn_logs,
                        self._fmt_dash_btn(template, font=font, radius=radius, pad=pad)
                    )

        leave_btn = getattr(self, "_btn_queue_leave_resume", None)
        if leave_btn is not None:
            try:
                leave_btn.setFixedHeight(height)
                if hasattr(self, "_paint_desktop_queue_leave_resume"):
                    has_jobs = bool(getattr(self, "render_queue", None)) and len(
                        self.render_queue
                    ) > 0
                    deferred = bool(getattr(self, "_queue_scheme_deferred", False)) and has_jobs
                    self._paint_desktop_queue_leave_resume(leave_btn, deferred=deferred)
            except RuntimeError:
                self._btn_queue_leave_resume = None

    def _refresh_library_view_styles(self) -> None:
        """Re-tint clips + rendered list/grid chrome from active tokens."""
        from steempeg.ui.library.library_styles import (
            library_grid_stylesheet,
            library_table_stylesheet,
        )

        grid_qss = library_grid_stylesheet()
        table_qss = library_table_stylesheet()
        for attr in ("grid_clips", "grid_rendered"):
            view = getattr(self, attr, None)
            if view is not None:
                _theme_style(view, grid_qss)
        ui = getattr(self, "ui", None)
        if ui is not None and hasattr(ui, "table_clips"):
            _theme_style(ui.table_clips, table_qss)
        if hasattr(self, "table_rendered"):
            _theme_style(self.table_rendered, table_qss)
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps(theme=True)

    def _refresh_open_settings_dialogs(self) -> None:
        """Live-tint open Settings and other themeable dialogs during theme preview / Save."""
        from PySide6.QtWidgets import QApplication, QDialog

        for widget in QApplication.topLevelWidgets():
            if not isinstance(widget, QDialog) or not widget.isVisible():
                continue
            apply = getattr(widget, "apply_ui_theme_chrome", None)
            if not callable(apply):
                continue
            try:
                apply()
            except Exception:
                pass

    def _refresh_ui_theme_surfaces(self, *, preview: bool = False) -> None:
        """Re-tint major chrome widgets after a UI theme switch (no layout/mask changes)."""
        from PySide6.QtCore import Qt
        from PySide6.QtGui import QColor, QPalette
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.design_tokens import with_tooltip_style
        from steempeg.ui.widgets.combo_chrome import settings_panel_stylesheet

        # Clip info is built once at open — close so the next show picks up tokens.
        clip_info = getattr(self, "_clip_info_popup", None)
        if clip_info is not None:
            try:
                clip_info.close()
            except RuntimeError:
                pass
            self._clip_info_popup = None

        neo = getattr(self, "neo_wrapper", None)
        if neo is not None:
            neo.update()

        scroll = getattr(self, "right_scroll", None)
        if scroll is not None:
            _theme_style(scroll, ut.neo_settings_scroll_stylesheet())
            from steempeg.ui.widgets.vertical_scrollbar import (
                ensure_steempg_vertical_scrollbar,
                settings_scrollbar_chrome,
            )

            ensure_steempg_vertical_scrollbar(
                scroll, chrome=settings_scrollbar_chrome()
            )
            vp = scroll.viewport()
            if vp is not None:
                vp.setAutoFillBackground(True)
                pal = vp.palette()
                qc = QColor(ut.neo_settings_panel_background())
                for group in (
                    QPalette.ColorGroup.Active,
                    QPalette.ColorGroup.Inactive,
                    QPalette.ColorGroup.Disabled,
                ):
                    pal.setColor(group, QPalette.ColorRole.Window, qc)
                    pal.setColor(group, QPalette.ColorRole.Base, qc)
                vp.setPalette(pal)

        if hasattr(self.ui, "settings_tabs"):
            _theme_style(
                self.ui.settings_tabs,
                ut.neo_settings_tabs_stylesheet(settings_panel_stylesheet())
            )
            for i in range(self.ui.settings_tabs.count()):
                page = self.ui.settings_tabs.widget(i)
                if page is None:
                    continue
                obj = page.objectName()
                if obj:
                    _theme_style(page, ut.neo_tab_page_stylesheet(obj))
                else:
                    _theme_style(
                        page,
                        f"background-color: {ut.neo_settings_panel_background()}; border: none;"
                    )

        for btn in getattr(self, "neo_nav_buttons", []) or []:
            _theme_style(btn, ut.neo_nav_pill_stylesheet())

        header = getattr(self, "player_header_frame", None)
        if header is not None:
            from steempeg.ui.player_outline import player_outline_immersive

            immersive = player_outline_immersive(self)
            _theme_style(
                header,
                ut.player_header_stylesheet(
                    force_outline=False if immersive else None
                )
            )

        vw = getattr(self, "video_wrapper", None)
        if vw is not None:
            from steempeg.ui.player_outline import player_outline_immersive

            immersive = player_outline_immersive(self)
            portable_theatre = bool(
                getattr(self, "_portable_shell", False)
                and getattr(self, "is_theater", False)
            )
            desktop_theatre = bool(
                getattr(self, "is_theater", False)
                and not getattr(self, "_portable_shell", False)
            )
            if immersive:
                _theme_style(
                    vw,
                    ut.player_video_wrapper_stylesheet(
                        background="black",
                        chrome_outline=False,
                    )
                )
            elif portable_theatre or desktop_theatre:
                _theme_style(
                    vw,
                    ut.player_video_wrapper_stylesheet(background="black")
                )
            else:
                _theme_style(vw, ut.player_video_wrapper_stylesheet())

        placeholder = getattr(self, "placeholder_frame", None)
        if placeholder is not None:
            _theme_style(placeholder, ut.player_placeholder_canvas_stylesheet())

        place_card = getattr(self, "place_card", None)
        if place_card is not None:
            _theme_style(place_card, ut.player_placeholder_card_stylesheet())

        lib = getattr(self, "library_views_container", None)
        if lib is not None:
            _theme_style(lib, ut.elevated_panel_stylesheet())

        dash = getattr(self, "render_dashboard", None)
        if dash is not None:
            _theme_style(
                dash,
                ut.elevated_panel_stylesheet(object_name="renderDashboard")
                + " QFrame#renderDashboard QLabel { border: none; background: transparent; }"
            )

        footer = getattr(self, "_footer_mega_pill", None)
        if footer is not None:
            _theme_style(footer, ut.footer_pill_stylesheet())

        dense = getattr(self, "_ui_density", None)
        from steempeg.ui.ui_density import COMFORT, toolbar_mega_pill_style

        if dense is None:
            dense = COMFORT

        self._apply_library_footer_theme(dense)

        lib_pill = getattr(self, "library_toolbar_pill", None)
        if lib_pill is not None:
            _theme_style(
                lib_pill,
                toolbar_mega_pill_style(dense, object_name="libraryToolbarPill")
            )

        chrome = getattr(self, "view_mode_chrome", None)
        if chrome is not None:
            panel = getattr(self, "_library_panel_mode", "clips")
            mode = getattr(self, "_clips_view_mode", None) or getattr(
                self, "current_view_mode", "grid"
            )
            if panel == "rendered":
                mode = getattr(self, "_rendered_view_mode", "grid")
            elif panel == "screenshots":
                mode = "grid"
            chrome.set_mode(mode, emit=False)
            chrome.set_grid_only(panel == "screenshots")
            chrome.apply_density(dense)
            self.toggle_style_active = chrome.toggle_style_active
            self.toggle_style_inactive = chrome.toggle_style_inactive

        tabs = getattr(self, "_library_tabs", None) or {}
        for tab in tabs.values():
            if hasattr(tab, "_apply_style"):
                tab._apply_style()

        self._apply_library_add_button_theme(dense)

        search_btn = getattr(self, "btn_search_pill", None)
        if search_btn is not None and hasattr(search_btn, "apply_density"):
            search_btn.apply_density(dense)

        tags_btn = getattr(self, "btn_tags_pill", None)
        if tags_btn is not None and hasattr(tags_btn, "apply_density"):
            tags_btn.apply_density(dense)

        filt = getattr(self, "btn_filter_pill", None)
        if filt is not None and hasattr(filt, "apply_density"):
            filt.apply_density(dense)

        for menu_attr in (
            "filter_menu",
            "rendered_filter_menu",
            "screenshots_filter_menu",
            "tags_menu",
            "search_menu",
            "note_menu",
        ):
            menu = getattr(self, menu_attr, None)
            if menu is not None and hasattr(menu, "apply_density"):
                try:
                    menu.apply_density(dense)
                except Exception:
                    pass

        from steempeg.ui.widgets.combo_chrome import (
            apply_dark_combo_popup,
            compact_combo_stylesheet,
            fit_combo_popup_to_contents,
        )

        combo = getattr(self, "combo_sort", None)
        if combo is not None:
            _theme_style(combo, compact_combo_stylesheet(settings_popup=True, dense=dense))
            apply_dark_combo_popup(combo, dense=dense)
            fit_combo_popup_to_contents(combo)

        self._refresh_dash_secondary_button_styles(dense)

        if hasattr(self, "refresh_logs_menu_chrome"):
            try:
                self.refresh_logs_menu_chrome()
            except Exception:
                pass

        timeline = getattr(self, "custom_timeline", None)
        if timeline is not None and hasattr(timeline, "_apply_timeline_chrome_stylesheet"):
            timeline._apply_timeline_chrome_stylesheet()
            canvas = getattr(timeline, "canvas", None)
            if canvas is not None:
                canvas.update()
            overview = timeline.horizontalScrollBar()
            if overview is not None:
                overview.update()

        queue_panel = getattr(self, "render_queue_panel", None)
        if queue_panel is not None and hasattr(queue_panel, "apply_ui_theme_chrome"):
            try:
                queue_panel.apply_ui_theme_chrome()
            except Exception:
                pass

        # Portable Render sheet — Queue rail + management strip (even if parked).
        for attr in ("_portable_render_strip", "_portable_queue_sidebar"):
            w = getattr(self, attr, None)
            if w is not None and hasattr(w, "apply_ui_theme_chrome"):
                try:
                    w.apply_ui_theme_chrome()
                except Exception:
                    pass
        for express_player in list((getattr(self, "_express_players", None) or {}).values()):
            try:
                express_player.apply_ui_theme_chrome()
            except Exception:
                pass
        sheet = getattr(self, "_portable_render_sheet_dlg", None)
        if sheet is not None and hasattr(sheet, "apply_ui_theme_chrome"):
            try:
                sheet.apply_ui_theme_chrome()
            except Exception:
                pass

        hud = getattr(self, "player_footer_frame", None)
        if hud is not None:
            from steempeg.ui.player_outline import player_outline_immersive

            immersive = player_outline_immersive(self)
            hud.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
            _theme_style(
                hud,
                with_tooltip_style(
                    ut.player_footer_stylesheet(
                        force_outline=False if immersive else None
                    )
                    + _PLAYBACK_BUTTONS_QSS
                )
            )

        self._refresh_player_footer_chrome(dense)

        if hasattr(self, "_refresh_immersive_esc_hint_chrome"):
            try:
                self._refresh_immersive_esc_hint_chrome()
            except Exception:
                pass

        from steempeg.ui.render_panel import (
            apply_render_panel_theme_chrome,
            apply_settings_panel_density,
        )

        apply_render_panel_theme_chrome(self.ui)
        apply_settings_panel_density(self.ui, dense)

        if hasattr(self, "refresh_export_presets_list"):
            try:
                self.refresh_export_presets_list()
            except Exception:
                pass

        self._refresh_library_view_styles()

        if hasattr(self, "refresh_clip_card_styles"):
            try:
                # Re-bake plate/footer/border from active theme tokens — edge-role
                # sync alone skips reapply when row roles are unchanged.
                self.refresh_clip_card_styles()
            except Exception:
                pass

        grid_shots = getattr(self, "grid_screenshots", None)
        if grid_shots is not None:
            try:
                for i in range(grid_shots.count()):
                    item = grid_shots.item(i)
                    if item is None:
                        continue
                    w = grid_shots.itemWidget(item)
                    if w is not None:
                        w.update()
            except Exception:
                pass

        self._refresh_open_settings_dialogs()

    def _refresh_player_footer_chrome(self, dense=None) -> None:
        """Re-tint volume/speed round buttons and footer pill clusters."""
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.design_tokens import (
            STYLE_TRIM_BUTTON,
            STYLE_TRIM_CANCEL_BUTTON,
            reattach_tooltip_style,
            with_tooltip_style,
        )
        from steempeg.ui.ui_density import COMFORT

        if dense is None:
            dense = getattr(self, "_ui_density", None) or COMFORT

        chip = int(getattr(dense, "chrome_chip", 40) or 40)
        chip_r = chip // 2

        for ctrl_attr in ("volume_control", "speed_control"):
            ctrl = getattr(self, ctrl_attr, None)
            if ctrl is not None and hasattr(ctrl, "apply_density"):
                ctrl.apply_density(dense)

        for pill_attr in ("pill_container", "trim_tools_pill", "marker_pill"):
            frame = getattr(self, pill_attr, None)
            if frame is not None:
                frame.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                _theme_style(frame, ut.player_chrome_pill_stylesheet(radius=chip_r))

        # Local QSS embeds QToolTip — re-bake after theme switch using live button radius
        # so Qt Fusion never drops border-radius when a pill button is < 40px.
        def _pill_qss(btn: QWidget, *, pressed: bool) -> str:
            r = max(1, min(btn.width() or 40, btn.height() or 40) // 2)
            extra = (
                "\nQPushButton:pressed { background: rgba(255, 255, 255, 60); }"
                if pressed
                else ""
            )
            return with_tooltip_style(
                f"QPushButton {{ background: transparent; border-radius: {r}px; border: none; }}\n"
                "QPushButton:hover { background: rgba(255, 255, 255, 40); }"
                + extra
            )

        for attr in ("btn_theater", "btn_fullscreen", "btn_add_marker"):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    _theme_style(btn, _pill_qss(btn, pressed=False))
                except RuntimeError:
                    pass
        for attr in (
            "btn_clipcut1",
            "btn_clipcut2",
            "btn_clipcutback",
            "btn_trim_advanced",
            "btn_screenshot",
            "btn_marker_settings",
        ):
            btn = getattr(self, attr, None)
            if btn is not None:
                try:
                    _theme_style(btn, _pill_qss(btn, pressed=True))
                except RuntimeError:
                    pass
        try:
            from steempeg.ui.player.controls.adaptive_trim_tools import (
                sync_trim_advanced_button_style,
            )

            sync_trim_advanced_button_style(self)
        except Exception:
            pass

        btn_trim = getattr(self, "btn_trim", None)
        if btn_trim is not None:
            try:
                tl = getattr(self, "custom_timeline", None)
                cancel = bool(tl is not None and getattr(tl, "is_trim_mode", False))
                if not cancel:
                    cancel = "cancel" in (btn_trim.text() or "").strip().lower()
                if hasattr(btn_trim, "set_trim_active"):
                    btn_trim.set_trim_active(cancel)
                    reattach_tooltip_style(btn_trim)
                else:
                    _theme_style(
                        btn_trim, STYLE_TRIM_CANCEL_BUTTON if cancel else STYLE_TRIM_BUTTON
                    )
            except RuntimeError:
                pass

        info = getattr(self, "btn_player_header_info", None)
        if info is not None:
            reattach_tooltip_style(info)
        if self._footer_interface_scale().factor != 1:
            self._apply_footer_interface_scale(dense=dense)

    def _footer_interface_scale(self):
        from steempeg.ui.interface_scale import InterfaceScale

        canvas = getattr(getattr(self, "custom_timeline", None), "canvas", None)
        return canvas.interface_scale if canvas is not None else InterfaceScale()

    def _apply_trim_button_scale(self, active: bool) -> None:
        scale = self._footer_interface_scale()
        self.btn_trim.setFixedHeight(scale.pixels(30))
        if not self.btn_trim.icon().isNull():
            icon = scale.pixels(16)
            self.btn_trim.setIconSize(QSize(icon, icon))
        if hasattr(self.btn_trim, "apply_trim_scale"):
            self.btn_trim.apply_trim_scale(active, scale, QApplication.font())
        else:
            _theme_style(
                self.btn_trim,
                tok.scaled_trim_button_style(active, scale, QApplication.font()),
            )
        feedback = getattr(self.btn_trim, "_press_feedback_filter", None)
        if feedback is not None:
            feedback.sync_rest()

    def _apply_footer_interface_scale(self, scale=None, *, dense=None) -> None:
        from steempeg.ui import ui_theme as ut
        from steempeg.ui.player.controls.adaptive_trim_tools import (
            schedule_sync_trim_tools_placement,
            sync_trim_advanced_button_style,
        )
        from steempeg.ui.ui_density import COMFORT
        from steempeg.ui.widgets.press_feedback import install_press_feedback

        layouts = getattr(self, "_footer_scaled_layouts", None)
        if layouts is None:
            return
        scale = scale or self._footer_interface_scale()
        dense = dense or getattr(self, "_ui_density", None) or COMFORT
        px = scale.pixels
        footer = self.player_footer_frame.layout()
        footer.setContentsMargins(px(15), px(12), px(15), px(12))
        footer.setSpacing(px(5))
        self._footer_timeline_gap.changeSize(0, px(6))
        for layout, gap in layouts:
            layout.setSpacing(px(gap))
        footer.invalidate()

        for control in (self.volume_control, self.speed_control):
            control.apply_density(dense, scale)
        self.ui.label_time.setMinimumWidth(px(170))
        _theme_style(
            self.ui.label_time,
            f"color: #cccccc; font-size: {px(13)}px; font-weight: bold; background: transparent;",
        )
        self._footer_controls_row.set_interface_scale(scale)

        chip = px(dense.chrome_chip)
        pill_qss = ut.player_chrome_pill_stylesheet(radius=px(dense.chrome_chip // 2))
        for pill in (self.pill_container, self.trim_tools_pill, self.marker_pill):
            pill.layout().setContentsMargins(px(5), 0, px(5), 0)
            pill.layout().setSpacing(px(4))
            _theme_style(pill, pill_qss)
        for button in (self.btn_theater, self.btn_fullscreen, self.btn_clipcut1,
                       self.btn_clipcut2, self.btn_clipcutback, self.btn_trim_advanced,
                       self.btn_add_marker, self.btn_marker_settings, self.btn_screenshot):
            button.setFixedSize(chip, chip)
            screenshot = button is self.btn_screenshot
            radius = px(max(6, dense.chrome_chip // 6) if screenshot else dense.chrome_chip // 2)
            hover = 30 if screenshot else 40
            pressed = 50 if screenshot else 60
            _theme_style(button, tok.with_tooltip_style(f"""
                QPushButton {{ background: transparent; border: none; border-radius: {radius}px; }}
                QPushButton:hover {{ background: rgba(255, 255, 255, {hover}); }}
                QPushButton:pressed {{ background: rgba(255, 255, 255, {pressed}); }}
            """))
            self._sync_chrome_button_icon_size(button, self._player_chrome_icon_size(dense))
        sync_trim_advanced_button_style(self)
        self._apply_theater_button_icon(closed=bool(getattr(self, "is_theater", False)))
        self._apply_trim_button_scale(self.custom_timeline.is_trim_mode)
        for button, width, height, icon in (
            (self.ui.btn_play, dense.play_w, dense.play_h, 48),
            (self.ui.btn_skip_back, dense.skip_w, dense.skip_h, 32),
            (self.ui.btn_skip_forward, dense.skip_w, dense.skip_h, 32),
        ):
            button.setMinimumSize(px(width), px(height))
            button.setMaximumSize(px(80 if button is self.ui.btn_play else 40), px(48))
            button.setIconSize(QSize(px(icon), px(icon)))
            install_press_feedback(button).sync_rest_icon_size()
        schedule_sync_trim_tools_placement(self)

    def _apply_player_interface_scale(self, scale) -> None:
        from steempeg.ui.player_header_layout import apply_player_header_density
        from steempeg.ui.ui_density import COMFORT

        self._apply_footer_interface_scale(scale)
        apply_player_header_density(self)
        self._apply_render_dashboard_density(
            getattr(self, "_ui_density", None) or COMFORT, scale_only=True
        )

        help_btn = getattr(getattr(self, "ui", None), "btn_preset_help", None)
        if help_btn is not None:
            tok.reattach_tooltip_style(help_btn)

        tl = getattr(self, "custom_timeline", None)
        if tl is not None and hasattr(tl, "apply_tooltip_theme"):
            try:
                tl.apply_tooltip_theme()
            except Exception:
                pass

        for attr in ("btn_add_clip", "btn_portable_render", "btn_render"):
            btn = getattr(self, attr, None)
            if btn is not None:
                tok.reattach_tooltip_style(btn)
        if hasattr(self, "_sync_library_selection_jumps"):
            self._sync_library_selection_jumps(scale=scale)

    def _apply_dark_shell(self):
        """Paint every major shell widget dark so unsettled layout never flashes white."""
        dark = self._current_app_bg()
        shell = f"background-color: {dark};"
        for attr in ("left_panel", "right_panel"):
            panel = getattr(self.ui, attr, None)
            if panel is not None:
                panel.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                panel.setAutoFillBackground(True)
                _theme_style(panel, shell)
        # Theme-aware visible handles first; Like a Portable may hide them after.
        try:
            from steempeg.ui.portable_splitter_reveal import (
                paint_desktop_splitter_handles,
                sync_portable_splitter_reveal,
            )

            paint_desktop_splitter_handles(self)
            sync_portable_splitter_reveal(self)
        except Exception:
            from steempeg.ui.layout_defaults import HORIZONTAL_SPLITTER_STYLESHEET

            splitter_qss = f"QSplitter {{ {shell} }} {HORIZONTAL_SPLITTER_STYLESHEET}"
            for splitter_attr in ("main_splitter", "right_h_splitter", "main_v_splitter"):
                splitter = getattr(self.ui, splitter_attr, None) or getattr(
                    self, splitter_attr, None
                )
                if splitter is not None:
                    splitter.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
                    _theme_style(splitter, splitter_qss)
