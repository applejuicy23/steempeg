"""Dedicated mini-editor for Custom export presets (v49).

Build / edit a recipe without hijacking the live Video Settings panel.
Soft monitor warning when quality ≫ screen; optional quality fallback for apply.
"""
from __future__ import annotations

import logging
import re

from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import (
    QComboBox,
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from steempeg.core import capabilities
from steempeg.ui.app_events import install_app_filter, remove_app_filter
from steempeg.render import pro_encoding as pro
from steempeg.render.encode_speed import ENCODE_SPEED_OPTIONS, normalize_encode_speed
from steempeg.render.export_presets import (
    get_preset_settings,
    load_presets_map,
    save_preset,
)
from steempeg.render.output_formats import (
    AUDIO_FORMATS,
    CONTAINERS,
    VIDEO_CODEC_ITEMS,
    resolve_video_encoder,
)
from steempeg.render.quality_presets import (
    build_quality_presets,
    format_quality_item,
    original_quality_label,
    parse_quality_height,
)
from steempeg.render.queue import RenderJobSettings
from steempeg.ui import design_tokens as tok
from steempeg.ui import ui_theme as ut
from steempeg.ui.message_dialog import (
    dialog_theme,
    steempeg_information,
    steempeg_question,
    steempeg_warning,
)
from steempeg.ui.render_pro_controls import preset_rows, pro_enabled, tune_rows
from steempeg.ui.ui_density import COMFORT
from steempeg.ui.widgets.combo_chrome import apply_dark_combo_popup
from steempeg.ui.widgets.dialog_chrome import SteempegDialog
from steempeg.ui.widgets.toggle_switch import ToggleSwitch
from steempeg.ui.widgets.vertical_scrollbar import ensure_steempg_vertical_scrollbar
from steempeg.ui.widgets.no_wheel_filter import install_no_wheel_value_filter
from steempeg.render.quality_presets import (
    is_direct_copy_text,
    is_original_reencode_text,
    original_reencode_label,
)

_log = logging.getLogger(__name__)

_FALLBACK_ORIGINAL = "Original"
_BITRATE_LEVELS = ("Ultra", "High", "Medium", "Low")
_FPS_CHOICES = (
    ("Original", "Original"),
    ("30 FPS", "30 FPS"),
    ("60 FPS", "60 FPS"),
)

# Match Video / Audio / Export Settings captions (render_panel._FIELD_LABEL_QSS).
_FIELD_LABEL_QSS = (
    "color: #8a8a8a; font-size: 13px; font-weight: bold;"
    f" background: transparent; font-family: {tok.FONT_APP};"
)
_SECTION_QSS = (
    "color: #ffffff; font-size: 15px; font-weight: bold;"
    f" background: transparent; font-family: {tok.FONT_APP};"
)

class _PresetCombo(QComboBox):
    """Keep mouse input and the list inside the same modal window."""

    _choices = None

    def showPopup(self):
        if self._choices is not None:
            self.hidePopup()
            return
        from steempeg.ui.widgets.combo_chrome import combo_popup_item_rules
        from steempeg.ui.pro_appearance import set_accent_stylesheet

        host = self.window()
        choices = QListView(host)
        self._choices = choices
        choices.setModel(self.model())
        choices.setFont(self.font())
        set_accent_stylesheet(choices, combo_popup_item_rules().replace(
            "QComboBox QAbstractItemView", "QListView"
        ))
        choices.setCurrentIndex(self.model().index(self.currentIndex(), self.modelColumn()))
        choices.clicked.connect(self._choose)
        choices.activated.connect(self._choose)
        origin = self.mapTo(host, QPoint(0, 0))
        below = host.height() - origin.y() - self.height()
        choices.ensurePolished()
        wanted = sum(choices.sizeHintForRow(i) for i in range(self.count())) + 16
        upwards = wanted > below and origin.y() > below
        height = min(wanted, origin.y() if upwards else below)
        y = origin.y() - height if upwards else origin.y() + self.height()
        choices.setGeometry(origin.x(), y, self.width(), height)
        choices.show()
        choices.raise_()
        choices.setFocus()
        choices.scrollTo(choices.currentIndex())
        install_app_filter(
            QApplication.instance(),
            self,
            QEvent.Type.KeyPress,
            QEvent.Type.MouseButtonPress,
            QEvent.Type.WindowDeactivate,
            QEvent.Type.Hide,
        )

    def _choose(self, index):
        if self._choices is None or not index.isValid():
            return
        if not index.flags() & Qt.ItemFlag.ItemIsEnabled:
            return
        row = index.row()
        self.hidePopup()
        self.setCurrentIndex(row)
        self.activated.emit(row)
        self.textActivated.emit(self.currentText())

    def hidePopup(self):
        choices = self._choices
        if choices is not None:
            self._choices = None
            remove_app_filter(QApplication.instance(), self)
            choices.hide()
            choices.deleteLater()
            self.setFocus()
        super().hidePopup()

    def eventFilter(self, obj, event):
        choices = self._choices
        if choices is not None:
            kind = event.type()
            if kind == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
                self.hidePopup()
                return True
            if kind == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
                if obj is not choices and not choices.isAncestorOf(obj):
                    self.hidePopup()
                    return obj is self
            if kind in (QEvent.Type.WindowDeactivate, QEvent.Type.Hide) and obj is self.window():
                self.hidePopup()
        return super().eventFilter(obj, event)


def _settings_combo_line_h(dense=COMFORT) -> int:
    """Same height math as Video Settings (render_panel.apply_settings_panel_density)."""
    field_font = int(dense.footer_font)
    border = 1 if dense.compact else 2
    pad_v = 7 if dense.scale >= 0.85 else 3
    return max(int(dense.combo_min_h), field_font + pad_v * 2 + border * 2 + 2)


def _field_cell(caption: str, combo: QComboBox) -> QVBoxLayout:
    """Caption above combo — same stack as Video Settings ``_field``."""
    box = QVBoxLayout()
    box.setSpacing(4)
    box.setContentsMargins(0, 0, 0, 0)
    lbl = QLabel(caption)
    lbl.setStyleSheet(_FIELD_LABEL_QSS)
    lbl.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
    box.addWidget(lbl, alignment=Qt.AlignmentFlag.AlignLeft)
    box.addWidget(combo)
    return box


def _section_title(text: str, icon_index: int | None = None) -> QWidget:
    from steempeg.ui.render_panel import _page_title_icon_label, _advanced_encoding_icon_label

    row = QWidget()
    row.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Preferred)
    layout = QHBoxLayout(row)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(8)
    layout.addWidget(_page_title_icon_label(icon_index) if icon_index is not None
                     else _advanced_encoding_icon_label())
    sec = QLabel(text)
    sec.setStyleSheet(_SECTION_QSS)
    layout.addWidget(sec)
    return row


def _apply_settings_combo_chrome(*combos: QComboBox) -> None:
    """Same face + height as Video Settings combos."""
    dense = COMFORT
    field_font = int(dense.footer_font)
    line_h = _settings_combo_line_h(dense)
    # Vertical padding from fixed height only — QSS padding-top/bottom + min-height
    # stacked with setMinimumHeight is what ballooned these rows in the dialog.
    field_bg, field_border, drop_bg = ut.render_settings_active_combo_colors()
    from steempeg.ui.widgets.combo_chrome import combo_popup_item_rules

    combo_qss = f"""
    QComboBox {{
        background-color: {field_bg}; color: #ffffff;
        border: 2px solid {field_border}; border-radius: 12px;
        padding: 0px 10px; font-size: {field_font}px; font-weight: bold;
        font-family: {tok.FONT_APP};
        min-height: {line_h}px; max-height: {line_h}px;
    }}
    QComboBox:hover {{ border: 2px solid #6b5a8e; }}
    QComboBox:disabled {{
        background-color: #262626; color: #5a5a5a; border: 2px solid #333333;
    }}
    QComboBox::drop-down {{
        subcontrol-origin: padding; subcontrol-position: top right;
        width: 30px; background-color: {drop_bg};
        border-left: 2px solid {field_border};
        border-top-right-radius: 10px; border-bottom-right-radius: 10px;
    }}
    QComboBox::drop-down:disabled {{ background-color: #1f1f1f; }}
    QComboBox::down-arrow {{
        width: 0; height: 0;
        border-left: 5px solid transparent; border-right: 5px solid transparent;
        border-top: 6px solid #cccccc;
    }}
    """ + combo_popup_item_rules(dense)
    for combo in combos:
        if combo is None:
            continue
        combo.setFixedHeight(line_h)
        combo.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        combo.setStyleSheet(combo_qss)
        apply_dark_combo_popup(combo, dense=dense)
        fnt = tok.pin_ui_font(combo.font())
        fnt.setBold(True)
        fnt.setPixelSize(field_font)
        combo.setFont(fnt)


def _screen_height_px() -> int:
    screen = QGuiApplication.primaryScreen()
    if screen is None:
        return 0
    try:
        return int(screen.availableGeometry().height())
    except Exception:
        return 0


def _set_combo_data(combo: QComboBox, data: object) -> None:
    idx = combo.findData(data)
    if idx >= 0:
        combo.setCurrentIndex(idx)


def _set_combo_text(combo: QComboBox, text: str) -> None:
    if not text:
        return
    idx = combo.findText(text)
    if idx >= 0:
        combo.setCurrentIndex(idx)


class PresetMiniEditor(SteempegDialog):
    """Create or edit a Custom export preset as its own surface."""

    def __init__(
        self,
        app,
        *,
        edit_name: str | None = None,
        seed: RenderJobSettings | None = None,
        parent=None,
    ):
        theme = dialog_theme(parent or getattr(app, "ui", None))
        title = "Edit preset" if edit_name else "Create preset"
        super().__init__(title, parent or getattr(app, "ui", None), **theme)
        self._app = app
        self._edit_name = " ".join((edit_name or "").strip().split()) or None
        # Form scrolls inside a fixed-height window; rows keep their natural height.
        self.setMinimumSize(580, 520)
        screen_h = _screen_height_px()
        self.resize(640, min(760, int(screen_h * 0.85)) if screen_h > 0 else 760)

        outer = self.content_layout
        outer.setSpacing(12)
        body = QWidget()
        body.setObjectName("presetEditorBody")
        body.setStyleSheet("QWidget#presetEditorBody { background: transparent; }")
        root = QVBoxLayout(body)
        root.setContentsMargins(0, 0, 12, 0)
        root.setSpacing(14)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")
        scroll.viewport().setStyleSheet("background: transparent;")
        scroll.setWidget(body)
        ensure_steempg_vertical_scrollbar(scroll)
        outer.addWidget(scroll, 1)

        name_col = QVBoxLayout()
        name_col.setSpacing(4)
        name_col.setContentsMargins(0, 0, 0, 0)
        name_lbl = QLabel("Name")
        name_lbl.setStyleSheet(_FIELD_LABEL_QSS)
        self._name = QLineEdit()
        self._name.setPlaceholderText("Enter preset name…")
        self._name.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        self._name.setStyleSheet(ut.presets_line_edit_stylesheet())
        self._name.setTextMargins(0, 0, 0, 0)
        self._name.ensurePolished()
        self._name.setFixedHeight(max(
            _settings_combo_line_h(), self._name.sizeHint().height(),
            self._name.fontMetrics().height() + 12,
        ))
        if self._edit_name:
            self._name.setText(self._edit_name)
        name_col.addWidget(name_lbl, alignment=Qt.AlignmentFlag.AlignLeft)
        name_col.addWidget(self._name)
        root.addLayout(name_col)

        # --- Video (2-col grid like Video Settings) ---
        root.addWidget(_section_title("Video", 1))

        self._quality = _PresetCombo()
        from steempeg.ui.icon_assets import start_render_mode_icon

        self._quality.addItem(start_render_mode_icon("original", 16), original_quality_label(None), "original")
        self._quality.addItem(original_reencode_label(), "reencode")
        for label, height in build_quality_presets(4320):
            self._quality.addItem(label, height)

        self._fallback = _PresetCombo()
        self._fallback.addItem("Direct Copy (always last resort)", _FALLBACK_ORIGINAL)
        for label, _height in build_quality_presets(4320):
            self._fallback.addItem(f"Then {label}", label)
        self._fallback.setToolTip(
            "If this quality cannot apply to the clip (taller than source), "
            "try this instead. Direct Copy is the final fallback."
        )

        self._bitrate = _PresetCombo()
        for level in _BITRATE_LEVELS:
            self._bitrate.addItem(level, level)

        self._fps = _PresetCombo()
        for label, data in _FPS_CHOICES:
            self._fps.addItem(label, data)

        self._codec = _PresetCombo()
        optional = set(capabilities.detect_optional_video_codecs())
        for item in VIDEO_CODEC_ITEMS:
            if item == "AV1" and "AV1" not in optional:
                continue
            if item == "VP9" and "VP9" not in optional:
                continue
            self._codec.addItem(item)

        self._encoder = _PresetCombo()
        encoders = capabilities.detect_supported_encoders()
        for display, codec in encoders:
            self._encoder.addItem(display, codec)
        if self._encoder.count() == 0:
            self._encoder.addItem("CPU (Software)", "libx264")

        self._speed = _PresetCombo()
        for opt in ENCODE_SPEED_OPTIONS:
            self._speed.addItem(opt.label, opt.id)

        video = QGridLayout()
        video.setContentsMargins(0, 0, 0, 0)
        video.setHorizontalSpacing(16)
        video.setVerticalSpacing(10)
        video.addLayout(_field_cell("Quality", self._quality), 0, 0)
        video.addLayout(_field_cell("If unavailable", self._fallback), 0, 1)
        video.addLayout(_field_cell("Bitrate tier", self._bitrate), 1, 0)
        video.addLayout(_field_cell("FPS", self._fps), 1, 1)
        video.addLayout(_field_cell("Codec", self._codec), 2, 0)
        video.addLayout(_field_cell("Encoder", self._encoder), 2, 1)
        video.addLayout(_field_cell("Encode speed", self._speed), 3, 0)
        video.setColumnStretch(0, 1)
        video.setColumnStretch(1, 1)
        root.addLayout(video)

        # --- Audio ---
        root.addWidget(_section_title("Audio", 2))

        from steempeg.ui.render_panel import _pro_toggle_row, _toggle_row

        self._smart_renderer = ToggleSwitch()
        self._smart_renderer.setAccessibleName("Smart Renderer")
        self._smart_renderer.setChecked(True)
        video.addLayout(_toggle_row(self._smart_renderer, "Smart Renderer"), 3, 1)

        self._mute = ToggleSwitch()
        self._mute.setAccessibleName("Disable Audio (Video Only)")
        root.addLayout(_toggle_row(self._mute, "Disable Audio (Video Only)"))

        self._audio_fmt = _PresetCombo()
        for fmt in AUDIO_FORMATS:
            self._audio_fmt.addItem(fmt)

        self._audio_br = _PresetCombo()
        for kbps in (96, 128, 160, 192):
            self._audio_br.addItem(f"{kbps} kbps", kbps)
        self._audio_br.setToolTip(
            "Target bitrate of the exported audio. A higher bitrate does not restore "
            "detail missing from the source. Choose Copy to keep the original audio "
            "without re-encoding."
        )

        audio = QGridLayout()
        audio.setContentsMargins(0, 0, 0, 0)
        audio.setHorizontalSpacing(16)
        audio.setVerticalSpacing(10)
        audio.addLayout(_field_cell("Audio format", self._audio_fmt), 0, 0)
        audio.addLayout(_field_cell("Audio bitrate", self._audio_br), 0, 1)
        audio.setColumnStretch(0, 1)
        audio.setColumnStretch(1, 1)
        root.addLayout(audio)

        # --- Export ---
        root.addWidget(_section_title("Export", 3))

        self._container = _PresetCombo()
        for c in CONTAINERS:
            self._container.addItem(c)

        export = QGridLayout()
        export.setContentsMargins(0, 0, 0, 0)
        export.setHorizontalSpacing(16)
        export.addLayout(_field_cell("Container", self._container), 0, 0)
        export.addWidget(QWidget(), 0, 1)
        export.setColumnStretch(0, 1)
        export.setColumnStretch(1, 1)
        root.addLayout(export)

        self._pro_on = pro_enabled(app)
        self._pro_carry: dict = {}
        self._pro_rate = _PresetCombo()
        for key, label in pro.RATE_CONTROL_OPTIONS:
            self._pro_rate.addItem(label, key)
        self._pro_quality = _PresetCombo()
        self._pro_preset = _PresetCombo()
        self._pro_tune = _PresetCombo()
        self._pro_keyint = _PresetCombo()
        for sec, label in pro.KEYINT_CHOICES:
            self._pro_keyint.addItem(label, sec)
        self._pro_ten_bit = ToggleSwitch()
        self._pro_ten_bit.setAccessibleName("10-bit color")
        self._pro_family = ""
        if self._pro_on:
            from steempeg.ui.widgets.pro_badge import ProBadge

            head = QHBoxLayout()
            head.setSpacing(8)
            head.addWidget(_section_title("Advanced Encoding"))
            head.addWidget(ProBadge(), alignment=Qt.AlignmentFlag.AlignVCenter)
            head.addStretch(1)
            root.addLayout(head)
            adv = QGridLayout()
            adv.setContentsMargins(0, 0, 0, 0)
            adv.setHorizontalSpacing(16)
            adv.setVerticalSpacing(10)
            adv.addLayout(_field_cell("Rate control", self._pro_rate), 0, 0)
            adv.addLayout(_field_cell("Constant quality", self._pro_quality), 0, 1)
            adv.addLayout(_field_cell("Encoder preset", self._pro_preset), 1, 0)
            adv.addLayout(_field_cell("Tune", self._pro_tune), 1, 1)
            adv.addLayout(_field_cell("Keyframe interval", self._pro_keyint), 2, 0)
            adv.setColumnStretch(0, 1)
            adv.setColumnStretch(1, 1)
            root.addLayout(adv)
            row, _ = _pro_toggle_row(self._pro_ten_bit, "10-bit color")
            root.addLayout(row)

        _apply_settings_combo_chrome(
            self._quality,
            self._fallback,
            self._bitrate,
            self._fps,
            self._codec,
            self._encoder,
            self._speed,
            self._audio_fmt,
            self._audio_br,
            self._container,
            self._pro_rate,
            self._pro_quality,
            self._pro_preset,
            self._pro_tune,
            self._pro_keyint,
        )

        root.addStretch(1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        btn_cancel = QPushButton("Cancel")
        btn_cancel.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_cancel.setStyleSheet(ut.about_secondary_button_stylesheet())
        btn_cancel.clicked.connect(self.reject)
        btn_save = QPushButton("Save")
        btn_save.setCursor(Qt.CursorShape.PointingHandCursor)
        btn_save.setStyleSheet(ut.about_accent_button_stylesheet())
        btn_save.clicked.connect(self._on_save)
        actions.addWidget(btn_cancel)
        actions.addWidget(btn_save)
        outer.addLayout(actions)

        self._quality.currentIndexChanged.connect(self._sync_original_locks)
        self._codec.currentIndexChanged.connect(self._sync_pro)
        self._encoder.currentIndexChanged.connect(self._sync_pro)
        self._pro_rate.currentIndexChanged.connect(self._sync_pro)
        self._pro_preset.currentIndexChanged.connect(self._sync_pro)
        self._mute.toggled.connect(self._sync_audio_enabled)
        self._audio_fmt.currentIndexChanged.connect(self._sync_audio_enabled)

        if seed is not None:
            self._load_settings(seed)
        elif self._edit_name:
            loaded = get_preset_settings(self._edit_name, app.load_user_settings)
            if loaded is not None:
                self._load_settings(loaded)
        else:
            # Sensible new-preset defaults.
            _set_combo_data(self._quality, 1080)
            _set_combo_data(self._fallback, _FALLBACK_ORIGINAL)
            _set_combo_data(self._bitrate, "High")
            _set_combo_data(self._fps, "Original")
            enc_pairs = [
                (self._encoder.itemText(i), str(self._encoder.itemData(i) or ""))
                for i in range(self._encoder.count())
            ]
            idx = capabilities.preferred_encoder_index(enc_pairs)
            if 0 <= idx < self._encoder.count():
                self._encoder.setCurrentIndex(idx)
            _set_combo_data(self._speed, "balanced")
            _set_combo_text(self._audio_fmt, "AAC")
            _set_combo_data(self._audio_br, 192)
            _set_combo_text(self._container, "MP4")

        self._sync_original_locks()
        self._sync_audio_enabled()
        install_no_wheel_value_filter(self)
        from steempeg.ui.render_panel import _match_settings_value_font

        for label in self.findChildren(QLabel, "settingsToggleCaption"):
            _match_settings_value_font(label, self._encoder)

    def _sync_original_locks(self) -> None:
        is_orig = self._quality.currentData() == "original"
        self._bitrate.setEnabled(not is_orig)
        self._codec.setEnabled(not is_orig)
        self._encoder.setEnabled(not is_orig)
        self._speed.setEnabled(not is_orig)
        self._fallback.setEnabled(isinstance(self._quality.currentData(), int))
        self._sync_pro()

    def _current_encoder(self) -> str:
        return str(
            resolve_video_encoder(
                self._codec.currentText(),
                str(self._encoder.currentData() or "libx264"),
                capabilities.av1_encoder_available(),
            )
        )

    def _refill(self, combo: QComboBox, rows, wanted) -> None:
        combo.blockSignals(True)
        combo.clear()
        for label, data in rows:
            combo.addItem(label, data)
        idx = combo.findData(wanted)
        combo.setCurrentIndex(idx if idx >= 0 else 0)
        combo.blockSignals(False)

    def _sync_pro(self, *_args) -> None:
        """Per-encoder choices and enable state of the PRO fields."""
        if not self._pro_on:
            return
        encoder = self._current_encoder()
        family = pro.pro_family(encoder)
        if family != self._pro_family:
            self._pro_family = family
            q = self._pro_quality.currentData()
            self._refill(
                self._pro_quality,
                [(label, value) for value, label in pro.quality_choices(encoder)],
                pro.clamp_quality(encoder, int(q) if q is not None else -1),
            )
            self._refill(
                self._pro_preset, preset_rows(encoder), self._pro_preset.currentData() or ""
            )
            self._refill(self._pro_tune, tune_rows(encoder), self._pro_tune.currentData() or "")
        video = self._quality.currentData() != "original"
        cq_ok = video and pro.supports_constant_quality(encoder)
        self._pro_rate.setEnabled(cq_ok)
        quality_on = cq_ok and self._pro_rate.currentData() == pro.RATE_QUALITY
        self._pro_quality.setEnabled(quality_on)
        self._bitrate.setEnabled(video and not quality_on and self._quality.currentData() != "reencode")
        preset_on = video and pro.supports_preset(encoder)
        self._pro_preset.setEnabled(preset_on)
        self._speed.setEnabled(video and not (preset_on and self._pro_preset.currentData()))
        self._pro_tune.setEnabled(video and pro.supports_tune(encoder))
        self._pro_keyint.setEnabled(video)
        self._pro_ten_bit.setEnabled(video and pro.supports_ten_bit(encoder))

    def _load_pro(self, settings: RenderJobSettings) -> None:
        self._pro_carry = {
            "pro_rate_control": settings.pro_rate_control,
            "pro_quality": settings.pro_quality,
            "pro_two_pass": settings.pro_two_pass,
            "pro_ten_bit": settings.pro_ten_bit,
            "pro_preset": settings.pro_preset,
            "pro_tune": settings.pro_tune,
            "pro_keyint_sec": settings.pro_keyint_sec,
        }
        if not self._pro_on:
            return
        encoder = self._current_encoder()
        self._pro_family = pro.pro_family(encoder)
        _set_combo_data(self._pro_rate, pro.normalize_rate_control(settings.pro_rate_control))
        self._refill(
            self._pro_quality,
            [(label, value) for value, label in pro.quality_choices(encoder)],
            pro.clamp_quality(encoder, settings.pro_quality),
        )
        self._refill(self._pro_preset, preset_rows(encoder), settings.pro_preset or "")
        self._refill(self._pro_tune, tune_rows(encoder), settings.pro_tune or "")
        _set_combo_data(self._pro_keyint, float(settings.pro_keyint_sec or 0.0))
        self._pro_ten_bit.setChecked(bool(settings.pro_ten_bit))

    def _pro_fields(self) -> dict:
        """PRO fields to save; untouched carry-over when PRO is off."""
        if not self._pro_on:
            return dict(self._pro_carry)
        q = self._pro_quality.currentData()
        return {
            "pro_rate_control": pro.normalize_rate_control(self._pro_rate.currentData()),
            "pro_quality": int(q) if q is not None else -1,
            "pro_two_pass": bool(self._pro_carry.get("pro_two_pass", False)),
            "pro_ten_bit": self._pro_ten_bit.isChecked(),
            "pro_preset": str(self._pro_preset.currentData() or ""),
            "pro_tune": str(self._pro_tune.currentData() or ""),
            "pro_keyint_sec": float(self._pro_keyint.currentData() or 0.0),
        }

    def _sync_audio_enabled(self) -> None:
        on = not self._mute.isChecked()
        self._audio_fmt.setEnabled(on)
        self._audio_br.setEnabled(on and self._audio_fmt.currentText() not in ("FLAC", "WAV", "Copy"))

    def _load_settings(self, settings: RenderJobSettings) -> None:
        q = settings.quality_text or ""
        if is_direct_copy_text(q) and "Target" not in q:
            _set_combo_data(self._quality, "original")
        elif is_original_reencode_text(q):
            _set_combo_data(self._quality, "reencode")
        else:
            h = parse_quality_height(q)
            if h > 0:
                _set_combo_data(self._quality, h)
            else:
                _set_combo_text(self._quality, q)

        fb = (getattr(settings, "quality_fallback", None) or _FALLBACK_ORIGINAL).strip()
        if fb.lower().startswith(("original", "direct copy")) or not fb:
            _set_combo_data(self._fallback, _FALLBACK_ORIGINAL)
        else:
            idx = self._fallback.findData(fb)
            if idx < 0:
                # Try match by height label prefix.
                fh = parse_quality_height(fb)
                if fh > 0:
                    want = format_quality_item(fh)
                    idx = self._fallback.findData(want)
            if idx >= 0:
                self._fallback.setCurrentIndex(idx)

        br = settings.bitrate_text or ""
        level = br.split(" - ")[0].strip() if " - " in br else ""
        if level in _BITRATE_LEVELS:
            _set_combo_data(self._bitrate, level)
        else:
            _set_combo_data(self._bitrate, "High")

        fps = settings.fps_text or ""
        if "Original" in fps:
            _set_combo_data(self._fps, "Original")
        elif "30" in fps:
            _set_combo_data(self._fps, "30 FPS")
        elif "60" in fps:
            _set_combo_data(self._fps, "60 FPS")
        else:
            _set_combo_data(self._fps, "Original")

        if settings.codec_text:
            _set_combo_text(self._codec, settings.codec_text)
        if settings.encoder_codec:
            _set_combo_data(self._encoder, settings.encoder_codec)
        elif settings.encoder_display:
            _set_combo_text(self._encoder, settings.encoder_display)
        _set_combo_data(self._speed, normalize_encode_speed(settings.encode_speed))

        self._mute.setChecked(bool(settings.mute_audio or settings.audio_only))
        self._smart_renderer.setChecked(settings.smart_renderer)
        if settings.audio_format:
            _set_combo_text(self._audio_fmt, settings.audio_format)
        m = re.search(r"(\d+)", settings.audio_bitrate_text or "")
        if m:
            kbps = int(m.group(1))
            if kbps > 0 and self._audio_br.findData(kbps) < 0:
                # Preserve an existing recipe rather than silently rewriting it
                # when its bitrate is outside today's standard Steam choices.
                self._audio_br.addItem(f"{kbps} kbps (saved)", kbps)
            _set_combo_data(self._audio_br, kbps)
        if settings.container_format:
            _set_combo_text(self._container, settings.container_format)
        self._load_pro(settings)
        self._sync_pro()

    def _build_settings(self) -> RenderJobSettings | None:
        qdata = self._quality.currentData()
        if qdata == "original":
            quality_text = original_quality_label(None)
            bitrate_text = "Unknown Mbps (Original)"
            codec_text = "H.265 (HEVC)"
            encoder_codec = "libx264"
            encoder_display = "CPU (Software)"
            encode_speed = "balanced"
            fallback = _FALLBACK_ORIGINAL
        else:
            quality_text = self._quality.currentText()
            if qdata == "reencode":
                bitrate_text = "Source Max"
            else:
                from steempeg.render.quality_presets import bitrate_mbps_for

                height = int(qdata or 1080)
                level = str(self._bitrate.currentData() or "High")
                presets = getattr(self._app, "steam_bitrate_presets", None) or {}
                mbps = bitrate_mbps_for(presets, level, height) or 0
                bitrate_text = f"{level} - {mbps:g} Mbps"
            codec_text = self._codec.currentText() or "H.265 (HEVC)"
            encoder_codec = str(self._encoder.currentData() or "libx264")
            encoder_display = self._encoder.currentText() or ""
            encode_speed = normalize_encode_speed(
                str(self._speed.currentData() or "balanced")
            )
            fb_data = self._fallback.currentData()
            fallback = (
                _FALLBACK_ORIGINAL
                if fb_data == _FALLBACK_ORIGINAL
                else str(fb_data or _FALLBACK_ORIGINAL)
            )

        fps_data = str(self._fps.currentData() or "Original")
        if fps_data == "Original":
            fps_text = "60 FPS (Original)"
        else:
            fps_text = fps_data

        mute = self._mute.isChecked()
        audio_fmt = self._audio_fmt.currentText() or "AAC"
        kbps = int(self._audio_br.currentData() or 192)
        audio_br = f"{kbps} kbps"

        return RenderJobSettings(
            quality_text=quality_text,
            fps_text=fps_text,
            bitrate_text=bitrate_text,
            codec_text=codec_text,
            encoder_codec=encoder_codec,
            encoder_display=encoder_display,
            audio_only=False,
            mute_audio=mute,
            smart_renderer=self._smart_renderer.isChecked(),
            audio_format=audio_fmt,
            audio_bitrate_text=audio_br,
            container_format=self._container.currentText() or "MP4",
            output_preset="Custom",
            encode_speed=encode_speed,
            quality_fallback=fallback,
            **self._pro_fields(),
        )

    def _maybe_warn_monitor(self, settings: RenderJobSettings) -> bool:
        """Ask when chosen quality is much taller than the monitor. False = cancel."""
        h = parse_quality_height(settings.quality_text)
        screen_h = _screen_height_px()
        if h <= 0 or screen_h <= 0:
            return True
        if h <= screen_h * 1.15:
            return True
        return steempeg_question(
            self,
            "Quality taller than your screen?",
            f"You picked {h}p, but this monitor is about {screen_h}p tall.\n\n"
            f"Encoding taller than the display is fine for upload / archive — "
            f"just checking it was on purpose.\n\n"
            f"Keep {h}p?",
        )

    def _on_save(self) -> None:
        name = " ".join((self._name.text() or "").strip().split())
        if not name:
            steempeg_warning(self, "Save preset", "Enter a name for the preset first.")
            return
        settings = self._build_settings()
        if settings is None:
            return
        if not self._maybe_warn_monitor(settings):
            return

        existing = load_presets_map(self._app.load_user_settings)
        if self._edit_name and name != self._edit_name and name in existing:
            steempeg_warning(
                self,
                "Save preset",
                f"A preset named “{name}” already exists.",
            )
            return
        if not self._edit_name and name in existing:
            if not steempeg_question(
                self,
                "Overwrite preset?",
                f"“{name}” already exists. Overwrite it?",
            ):
                return

        try:
            if self._edit_name and name != self._edit_name:
                from steempeg.render.export_presets import rename_preset

                # Save under old key first, then rename — or save new + delete old.
                key = save_preset(
                    self._edit_name,
                    settings,
                    load_settings=self._app.load_user_settings,
                    save_settings=self._app.save_user_settings,
                )
                key = rename_preset(
                    key,
                    name,
                    load_settings=self._app.load_user_settings,
                    save_settings=self._app.save_user_settings,
                )
            else:
                key = save_preset(
                    name,
                    settings,
                    load_settings=self._app.load_user_settings,
                    save_settings=self._app.save_user_settings,
                )
        except Exception as exc:
            _log.exception("Preset mini-editor save failed")
            steempeg_warning(self, "Save preset", str(exc))
            return

        self._saved_name = key
        steempeg_information(self, "Preset saved", f"Saved “{key}”.")
        self.accept()


def open_preset_mini_editor(
    app,
    *,
    edit_name: str | None = None,
    seed: RenderJobSettings | None = None,
) -> str | None:
    """Open the editor; return saved preset name or None if cancelled."""
    dlg = PresetMiniEditor(
        app,
        edit_name=edit_name,
        seed=seed,
        parent=getattr(app, "ui", None),
    )
    try:
        if dlg.exec() != dlg.DialogCode.Accepted:
            return None
        return getattr(dlg, "_saved_name", None)
    finally:
        dlg.deleteLater()
