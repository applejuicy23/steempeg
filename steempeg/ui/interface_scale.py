"""Runtime UI scaling in Qt logical pixels, independent of screen DPI."""
from dataclasses import dataclass

from PySide6.QtCore import QObject, QTimer, Signal


@dataclass(frozen=True)
class InterfaceScale:
    percent: int = 100
    startup_percent: int = 100

    @property
    def factor(self) -> float:
        # Qt already applied the startup preference to its coordinate system.
        return self.percent / self.startup_percent

    def pixels(self, base: float) -> int:
        return round(base * self.factor)


class InterfaceScaleController(QObject):
    """Share one runtime scale and coalesce rapid shortcut presses."""

    changed = Signal(object)
    shortcuts_enabled_changed = Signal(bool)

    def __init__(self, startup_percent: int, steps: tuple[int, ...], parent=None):
        super().__init__(parent)
        startup_percent = startup_percent or 100
        self.scale = InterfaceScale(startup_percent, startup_percent)
        self._steps = steps
        self._target = startup_percent
        self.shortcuts_enabled = True
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._apply)

    def step(self, direction: int) -> None:
        if not self.shortcuts_enabled:
            return
        index = self._steps.index(self._target)
        self.request_percent(self._steps[max(0, min(index + direction, len(self._steps) - 1))])

    def set_shortcuts_enabled(self, enabled: bool) -> None:
        if enabled == self.shortcuts_enabled:
            return
        self.shortcuts_enabled = enabled
        if not enabled:
            self._timer.stop()
            self._target = self.scale.percent
        self.shortcuts_enabled_changed.emit(enabled)

    def request_percent(self, percent: int) -> None:
        if percent in self._steps and percent != self._target:
            self._target = percent
            self._timer.start(45)

    def set_percent_now(self, percent: int) -> bool:
        """Apply ``percent`` immediately regardless of hotkey toggle state."""
        if percent not in self._steps:
            return False
        self._timer.stop()
        self._target = percent
        if self._target != self.scale.percent:
            self._apply()
        return self.scale.percent == percent

    def _apply(self) -> None:
        if self._target != self.scale.percent:
            self.scale = InterfaceScale(self._target, self.scale.startup_percent)
            self.changed.emit(self.scale)
