"""A YouTube-style expandable volume control with mute memory.

Collapsed it is a round mute button; on hover it animates open to reveal a volume
slider and a percentage label. The icon swaps with the level and the last non-zero
volume is remembered across mutes. The owning player connects to ``self.slider``.
"""
import os

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QRect, QSize, Qt
from PySide6.QtGui import QFont, QIcon
from PySide6.QtWidgets import QLabel, QPushButton, QWidget

from steempeg.infra.paths import get_resource_path
from steempeg.ui import design_tokens as tok
from steempeg.ui.interface_scale import InterfaceScale
from steempeg.ui.player_boost import (
    VOLUME_CEILING_DEFAULT,
    get_volume_boost_ceiling,
)
from steempeg.ui.widgets import SmartSliderFilter
from steempeg.ui.widgets.press_feedback import repaint_widget_margin
from steempeg.ui.widgets.gradient_slider import (
    LEVEL_LABEL_GAP,
    LEVEL_LABEL_W,
    LEVEL_SLIDER_WIDTH,
    LevelGradientSlider,
    level_expand_width,
    level_slider_x,
)

def _round_btn_style(size: int = 40) -> str:
    from steempeg.ui import ui_theme as ut

    radius = max(1, size // 2)
    return tok.with_tooltip_style(ut.player_chrome_round_button_stylesheet(radius=radius))


def _drag_value_font() -> QFont:
    from PySide6.QtGui import QFont as _QF

    return tok.ui_qfont(9, weight=_QF.Weight.Bold)


def apply_level_control_scale(control, scale: InterfaceScale, chip: int, icon_size) -> None:
    """Keep control geometry, its slider hit area, and hover animation in sync."""
    px = scale.pixels
    expanded = not control.slider.isHidden()
    if control.anim_max.state() == QPropertyAnimation.State.Running:
        expanded = control.anim_max.endValue() != getattr(control, "_collapsed_w", 44)
    control.anim.stop()
    control.anim_max.stop()
    size = px(chip)
    control.setFixedHeight(size)
    control.btn_icon.setFixedSize(size, size)
    control.btn_icon.setIconSize(QSize(*(px(value) for value in icon_size)))
    control.btn_icon.setStyleSheet(_round_btn_style(size))

    width, height = px(LEVEL_SLIDER_WIDTH), px(30)
    label_w, label_h = px(LEVEL_LABEL_W), px(20)
    slider_x = px(level_slider_x(chip))
    label_x = slider_x + width + px(LEVEL_LABEL_GAP)
    control.slider.set_interface_scale(scale)
    control.slider.setFixedSize(width, height)
    control.slider.move(slider_x, max(0, (size - height) // 2))
    control.lbl_percent.setFixedSize(label_w, label_h)
    control.lbl_percent.move(label_x, max(0, (size - label_h) // 2))
    font = _drag_value_font()
    font.setPointSizeF(font.pointSizeF() * scale.factor)
    control.lbl_percent.setFont(font)
    control._collapsed_w = px(chip + 4)
    control._expand_w = label_x + label_w
    control.setFixedWidth(control._expand_w if expanded else control._collapsed_w)
    control.slider.setVisible(expanded)
    control.lbl_percent.setVisible(expanded)


class VolumeControlWidget(QWidget):
    """ Smart YouTube-style expandable volume control with Mute Memory """
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(40)
        self.setFixedWidth(44) 
        self.setStyleSheet("background: transparent;")

        self.previous_volume = 100
        self.is_muted = False

        
        self.icon_vol1 = QIcon()
        self.icon_vol2 = QIcon()
        self.icon_vol3 = QIcon()
        self.icon_off = QIcon()
        
        path_1 = get_resource_path("buttonvolume1.png")
        path_2 = get_resource_path("buttonvolume2.png")
        path_3 = get_resource_path("buttonvolume3.png")
        path_off = get_resource_path("volumeoff.png")
        
        if os.path.exists(path_1): self.icon_vol1 = QIcon(path_1)
        if os.path.exists(path_2): self.icon_vol2 = QIcon(path_2)
        if os.path.exists(path_3): self.icon_vol3 = QIcon(path_3)
        if os.path.exists(path_off): self.icon_off = QIcon(path_off)

        # 1. Round button
        self.btn_icon = QPushButton(self)
        self.btn_icon.setFixedSize(40, 40)
        self.btn_icon.move(0, 0)
        self.btn_icon.setCursor(Qt.PointingHandCursor)
        self.btn_icon.setToolTip("Mute / Unmute Volume")
        self.btn_icon.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.btn_icon.setStyleSheet(_round_btn_style(40))
        
        # Set maximum volume (3) by default
        if not self.icon_vol3.isNull():
            self.btn_icon.setIcon(self.icon_vol3)
            self.btn_icon.setIconSize(QSize(24, 24))
        else:
            self.btn_icon.setText("🔊") 

        self.btn_icon.clicked.connect(self.toggle_mute)

        # 2. The Volume Slider — groove sits LEVEL_SLIDER_GAP past the mute circle
        # (widget X is inset by handle radius so the 0%/100% knob is not clipped).
        self.slider = LevelGradientSlider(Qt.Horizontal, self)
        self.slider.setRange(0, VOLUME_CEILING_DEFAULT)
        self.slider.setValue(100)
        self.slider.setFixedSize(LEVEL_SLIDER_WIDTH, 30)
        self.slider.setCursor(Qt.PointingHandCursor)

        # Enabling Smart Click
        self.smart_filter = SmartSliderFilter(self.slider)
        self.slider.installEventFilter(self.smart_filter)

        # 3. Percentage Text
        self.lbl_percent = QLabel("100%", self)
        self.lbl_percent.setFixedSize(LEVEL_LABEL_W, 20)
        self.lbl_percent.setFont(_drag_value_font())
        self.lbl_percent.setStyleSheet(
            f"color: white; font-family: {tok.FONT_APP}; font-weight: bold; background: transparent;"
        )
        self.lbl_percent.setAlignment(Qt.AlignCenter)

        self._layout_strip(40)

        self.slider.hide()
        self.lbl_percent.hide()

        # 4. Smooth Expansion Animations
        self.anim = QPropertyAnimation(self, b"minimumWidth")
        self.anim.setDuration(200)
        self.anim.setEasingCurve(QEasingCurve.OutCubic)

        self.anim_max = QPropertyAnimation(self, b"maximumWidth")
        self.anim_max.setDuration(200)
        self.anim_max.setEasingCurve(QEasingCurve.OutCubic)
        self.anim_max.valueChanged.connect(self._repaint_width_transition)
        self.anim_max.finished.connect(self.hide_items)
        self._last_painted_w = self.width()

        self.slider.valueChanged.connect(self.update_text)

        self.slider.sliderReleased.connect(self.on_slider_released)

        self.apply_volume_ceiling(get_volume_boost_ceiling())

    def toggle_mute(self):
        """ Handles the button click to mute or restore volume """
        if self.is_muted or self.slider.value() == 0:
            # Unmute: Restore to previous volume (default to 100 if it was 0)
            restore_val = self.previous_volume if self.previous_volume > 0 else 100
            if restore_val > self.slider.maximum():
                restore_val = self.slider.maximum()
            self.slider.setValue(restore_val)
        else:
            # Mute: Save current volume and drop to 0
            self.previous_volume = self.slider.value()
            self.slider.setValue(0)

    def apply_volume_ceiling(self, ceiling: int | None = None) -> int:
        """Resize the slider max (100–500%). Clamps value + mute memory."""
        try:
            ceiling = int(ceiling) if ceiling is not None else get_volume_boost_ceiling()
        except (TypeError, ValueError):
            ceiling = VOLUME_CEILING_DEFAULT
        ceiling = max(VOLUME_CEILING_DEFAULT, ceiling)
        cur = int(self.slider.value())
        self.slider.setMaximum(ceiling)
        # Unity tick + hot boost zone only when ceiling is above 100%.
        self.slider.set_unity_value(100 if ceiling > 100 else None)
        if cur > ceiling:
            self.slider.setValue(ceiling)
        if self.previous_volume > ceiling:
            self.previous_volume = ceiling
        # Refresh label / icon for the (possibly clamped) value.
        self.update_text(self.slider.value())
        return ceiling

    def update_text(self, val):
        """ Updates the text AND dynamically swaps the icon based on the slider value """
        self.lbl_percent.setText(f"{val}%")
        
        if val == 0:
            # Mute
            if not self.icon_off.isNull(): self.btn_icon.setIcon(self.icon_off)
            else: self.btn_icon.setText("🔇")
            self.is_muted = True
        else:
            # Stage icons across the current ceiling so boost ranges still feel graded.
            hi = max(1, int(self.slider.maximum()) or VOLUME_CEILING_DEFAULT)
            t1 = max(1, hi // 3)
            t2 = max(t1 + 1, (2 * hi) // 3)
            if val < t1:
                target_icon = self.icon_vol1
                fallback_txt = "🔈"
            elif val <= t2:
                target_icon = self.icon_vol2
                fallback_txt = "🔉"
            else:
                target_icon = self.icon_vol3
                fallback_txt = "🔊"

            if not target_icon.isNull(): 
                self.btn_icon.setIcon(target_icon)
            else: 
                self.btn_icon.setText(fallback_txt)
                
            self.is_muted = False
            self.previous_volume = val


    def enterEvent(self, event):
        """ Expands the volume widget and shows the slider """
        self.anim.stop()
        self.anim_max.stop()
        
        self.slider.show()
        self.lbl_percent.show()
        
        expand = getattr(self, "_expand_w", level_expand_width(40))
        self.anim.setStartValue(self.width())
        self.anim.setEndValue(expand)
        self.anim_max.setStartValue(self.width())
        self.anim_max.setEndValue(expand)
        
        self.anim.start()
        self.anim_max.start()
        super().enterEvent(event)

    def leaveEvent(self, event):
        """ Collapses the volume widget back to a button """
        # SAFETY CHECK: If the user is actively dragging the slider, DO NOT hide it!
        if self.slider.isSliderDown():
            super().leaveEvent(event)
            return
            
        self.anim.stop()
        self.anim_max.stop()
        
        self.anim.setStartValue(self.width())
        collapsed = getattr(self, "_collapsed_w", 44)
        self.anim.setEndValue(collapsed)
        self.anim_max.setStartValue(self.width())
        self.anim_max.setEndValue(collapsed)
        
        self.anim.start()
        self.anim_max.start()
        
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event):
        """ Ensures the widget collapses if the user released the mouse outside the widget area """
        super().mouseReleaseEvent(event)
        
        # If the mouse was released outside our hitbox, force collapse
        if not self.rect().contains(event.position().toPoint()):
            self.leaveEvent(event)
    def on_slider_released(self):
        """ Triggered when the user lets go of the slider. """
        # If the mouse is already outside the widget when released, collapse it smoothly!
        if not self.underMouse():
            self.anim.stop()
            self.anim_max.stop()
            
            self.anim.setStartValue(self.width())
            collapsed = getattr(self, "_collapsed_w", 44)
            self.anim.setEndValue(collapsed)
            self.anim_max.setStartValue(self.width())
            self.anim_max.setEndValue(collapsed)

            self.anim.start()
            self.anim_max.start()

    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        self._repaint_width_transition()

    def _repaint_width_transition(self, *_args) -> None:
        cur_w = self.width()
        span_w = max(int(getattr(self, "_last_painted_w", cur_w)), cur_w)
        self._last_painted_w = cur_w
        repaint_widget_margin(self, pad=4, extra_rect=QRect(0, 0, span_w, self.height()))

    def hide_items(self):
        if self.anim_max.endValue() == getattr(self, "_collapsed_w", 44):
            self.slider.hide()
            self.lbl_percent.hide()
            # Repaint the full expanded span + margin so fractional-DPI slivers clear.
            cur_w = self.width()
            span_w = max(
                int(getattr(self, "_last_painted_w", cur_w)),
                int(getattr(self, "_expand_w", cur_w)),
                cur_w,
            )
            self._last_painted_w = cur_w
            repaint_widget_margin(self, pad=4, extra_rect=QRect(0, 0, span_w, self.height()))

    def _layout_strip(self, btn_size: int) -> None:
        """Place strip + percent so the groove hugs the mute circle like old builds."""
        sx = level_slider_x(btn_size)
        sy = max(0, (btn_size - 30) // 2)
        self.slider.move(sx, sy)
        self.lbl_percent.move(sx + LEVEL_SLIDER_WIDTH + LEVEL_LABEL_GAP, max(0, (btn_size - 20) // 2))
        self._expand_w = level_expand_width(btn_size)

    def apply_density(self, dense, scale: InterfaceScale = InterfaceScale()) -> None:
        """Scale round mute button with chrome density (keep circular radius)."""
        sz = int(getattr(dense, "chrome_chip", 40) or 40)
        icon = max(16, sz - 16)
        apply_level_control_scale(self, scale, sz, (icon, icon))
