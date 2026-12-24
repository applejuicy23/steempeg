"""Read SDL2 game controllers from Qt's GUI thread on Linux / Steam Deck."""
from __future__ import annotations

import ctypes as ct
import ctypes.util
import logging
import math
import time
from collections.abc import Callable

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication

from steempeg.input.gamepad import DeckButton, GamepadBus

_log = logging.getLogger(__name__)
_GAMECONTROLLER = 0x2000  # SDL_INIT_GAMECONTROLLER
_POLL_MS = 16
_DISCOVERY_MS = 750
_DISCOVERY_S = _DISCOVERY_MS / 1000.0
_AXIS_ON = 18000
_AXIS_OFF = 12000
_REPEAT_DELAY_S = 0.38
_REPEAT_INTERVAL_S = 0.105

# SDL_GameControllerButton uses Xbox positions. Skip GUIDE (Steam) and
# everything after the D-pad, including the system's Quick Access button.
_BUTTONS = {
    0: DeckButton.A, 1: DeckButton.B, 2: DeckButton.X, 3: DeckButton.Y,
    4: DeckButton.VIEW, 6: DeckButton.MENU,
    7: DeckButton.L3, 8: DeckButton.R3,
    9: DeckButton.L1, 10: DeckButton.R1,
    11: DeckButton.DPAD_UP, 12: DeckButton.DPAD_DOWN,
    13: DeckButton.DPAD_LEFT, 14: DeckButton.DPAD_RIGHT,
}
_TRIGGERS = {4: DeckButton.L2, 5: DeckButton.R2}
_REPEAT_BUTTONS = frozenset({
    DeckButton.DPAD_UP,
    DeckButton.DPAD_DOWN,
    DeckButton.DPAD_LEFT,
    DeckButton.DPAD_RIGHT,
})


def _open_sdl_cdll():
    candidates: list[str] = ["libSDL2-2.0.so.0", "libSDL2.so"]
    found = ctypes.util.find_library("SDL2")
    if found and found not in candidates:
        candidates.append(found)
    last_error: OSError | None = None
    for name in candidates:
        try:
            return ct.CDLL(name)
        except OSError as exc:
            last_error = exc
    raise last_error or OSError("libSDL2 shared library not found")


def _load_sdl():
    """Use the host SDL2 ABI, including distributions using sdl2-compat."""
    lib = _open_sdl_cdll()
    ptr, integer = ct.c_void_p, ct.c_int
    for name, result, args in (
        ("SDL_InitSubSystem", integer, [ct.c_uint32]),
        ("SDL_QuitSubSystem", None, [ct.c_uint32]),
        ("SDL_GetError", ct.c_char_p, []),
        ("SDL_NumJoysticks", integer, []),
        ("SDL_IsGameController", integer, [integer]),
        ("SDL_GameControllerOpen", ptr, [integer]),
        ("SDL_GameControllerClose", None, [ptr]),
        ("SDL_GameControllerGetAttached", integer, [ptr]),
        ("SDL_GameControllerUpdate", None, []),
        ("SDL_GameControllerGetButton", ct.c_uint8, [ptr, integer]),
        ("SDL_GameControllerGetAxis", ct.c_int16, [ptr, integer]),
        ("SDL_GameControllerEventState", integer, [integer]),
        ("SDL_JoystickEventState", integer, [integer]),
        ("SDL_JoystickGetDeviceInstanceID", ct.c_int32, [integer]),
        ("SDL_GameControllerName", ct.c_char_p, [ptr]),
    ):
        fn = getattr(lib, name)
        fn.argtypes = args
        fn.restype = result
    set_hint = getattr(lib, "SDL_SetHint", None)
    if set_hint is not None:
        set_hint.argtypes = [ct.c_char_p, ct.c_char_p]
        set_hint.restype = integer
    return lib


def _stick_direction(
    lx: int,
    ly: int,
    previous: set[DeckButton] | None,
) -> DeckButton | None:
    """Map left analog stick to a single cardinal D-pad direction with hysteresis."""
    horiz_btn = DeckButton.DPAD_LEFT if lx < 0 else DeckButton.DPAD_RIGHT
    vert_btn = DeckButton.DPAD_UP if ly < 0 else DeckButton.DPAD_DOWN
    horiz_thr = _AXIS_OFF if previous and horiz_btn in previous else _AXIS_ON
    vert_thr = _AXIS_OFF if previous and vert_btn in previous else _AXIS_ON
    ax, ay = abs(lx), abs(ly)
    horiz_active = ax >= horiz_thr
    vert_active = ay >= vert_thr
    if horiz_active and vert_active:
        return horiz_btn if ax >= ay else vert_btn
    if horiz_active:
        return horiz_btn
    if vert_active:
        return vert_btn
    return None


class LinuxGamepad(QObject):
    """Poll SDL2 controllers while Console mode is enabled and Steempeg has focus."""

    def __init__(
        self,
        qapp: QApplication,
        bus: GamepadBus,
        *,
        clock: Callable[[], float] = time.monotonic,
    ):
        super().__init__(qapp)
        self._bus = bus
        self._clock = clock
        self._sdl = None
        self._pads: dict[int, object] = {}
        self._next_discovery = 0.0
        self._previous: set[DeckButton] | None = None
        self._pressed: set[DeckButton] = set()
        self._repeat_next: dict[DeckButton, float] = {}
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._poll)
        qapp.applicationStateChanged.connect(self._focus_changed)
        qapp.aboutToQuit.connect(self.stop)

    def set_enabled(self, enabled: bool) -> None:
        if not enabled:
            self.stop()
            return
        if self._sdl is not None:
            return
        try:
            lib = _load_sdl()
            set_hint = getattr(lib, "SDL_SetHint", None)
            if set_hint is not None:
                # Qt owns the window, not SDL. Allow updates without an SDL window.
                set_hint(b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1")
                # Keep positional South=A / East=B / West=X / North=Y on Switch pads too.
                set_hint(b"SDL_GAMECONTROLLER_USE_BUTTON_LABELS", b"0")
            if lib.SDL_InitSubSystem(_GAMECONTROLLER) != 0:
                raise OSError(lib.SDL_GetError())
        except (AttributeError, OSError) as exc:
            _log.warning("Console mode: SDL2 controller input unavailable: %s", exc)
            return
        self._sdl = lib
        self._next_discovery = 0.0
        # Qt owns the event loop. Do not build up an unread SDL event queue.
        lib.SDL_JoystickEventState(0)
        lib.SDL_GameControllerEventState(0)
        self._focus_changed(QApplication.applicationState())

    def _release_buttons(self) -> None:
        self._previous = None
        self._repeat_next.clear()
        for button in list(self._pressed):
            if button in self._pressed:
                self._pressed.discard(button)
                self._bus.release(button)

    def _focus_changed(self, state: Qt.ApplicationState) -> None:
        self._timer.stop()
        self._release_buttons()
        if self._sdl is not None and state == Qt.ApplicationState.ApplicationActive:
            self._next_discovery = 0.0
            self._timer.start(0)

    def _sync_controllers(self, lib) -> None:
        for inst_id, pad in list(self._pads.items()):
            if not lib.SDL_GameControllerGetAttached(pad):
                lib.SDL_GameControllerClose(pad)
                del self._pads[inst_id]
                _log.info("Console mode: SDL2 game controller disconnected (id=%s)", inst_id)
        for index in range(lib.SDL_NumJoysticks()):
            if not lib.SDL_IsGameController(index):
                continue
            inst_id = int(lib.SDL_JoystickGetDeviceInstanceID(index))
            if inst_id < 0 or inst_id in self._pads:
                continue
            pad = lib.SDL_GameControllerOpen(index)
            if pad:
                self._pads[inst_id] = pad
                raw_name = lib.SDL_GameControllerName(pad)
                name = raw_name.decode("utf-8", errors="replace") if raw_name else "unknown"
                _log.info(
                    "Console mode: SDL2 game controller connected (id=%s, name=%s)",
                    inst_id, name,
                )

    def stop(self) -> None:
        self._timer.stop()
        self._release_buttons()
        if self._sdl is None:
            return
        for pad in self._pads.values():
            self._sdl.SDL_GameControllerClose(pad)
        self._pads.clear()
        self._next_discovery = 0.0
        self._sdl.SDL_QuitSubSystem(_GAMECONTROLLER)
        self._sdl = None

    def _poll(self) -> None:
        lib = self._sdl
        if lib is None:
            return
        now = self._clock()
        lib.SDL_GameControllerUpdate()
        if not self._pads or now >= self._next_discovery:
            had_pads = bool(self._pads)
            self._sync_controllers(lib)
            self._next_discovery = now + _DISCOVERY_S
            if had_pads and not self._pads:
                self._release_buttons()
        if not self._pads:
            self._timer.start(_DISCOVERY_MS)
            return

        previous = self._previous
        down: set[DeckButton] = set()
        for pad in list(self._pads.values()):
            for code, btn in _BUTTONS.items():
                if lib.SDL_GameControllerGetButton(pad, code):
                    down.add(btn)
            for axis, btn in _TRIGGERS.items():
                # SDL normalizes triggers to 0..32767. Use hysteresis near half travel.
                threshold = _AXIS_OFF if previous and btn in previous else _AXIS_ON
                if lib.SDL_GameControllerGetAxis(pad, axis) >= threshold:
                    down.add(btn)
            lx = int(lib.SDL_GameControllerGetAxis(pad, 0))
            ly = int(lib.SDL_GameControllerGetAxis(pad, 1))
            stick_btn = _stick_direction(lx, ly, previous)
            if stick_btn is not None:
                down.add(stick_btn)

        # Arm the next tick before an action enters a nested QDialog.exec().
        self._timer.start(_POLL_MS)
        self._previous = down
        if previous is None:
            return  # Ignore buttons already held on connect or focus return.

        for button in list(self._pressed - down):
            if self._previous is not down:
                return  # A modal action processed another tick or lost focus.
            self._repeat_next.pop(button, None)
            if button in self._pressed:
                self._pressed.discard(button)
                self._bus.release(button)

        for button in sorted(down - previous, key=lambda btn: btn.value):
            if self._previous is not down:
                return  # A modal action processed another tick or lost focus.
            if button in _REPEAT_BUTTONS:
                self._repeat_next[button] = now + _REPEAT_DELAY_S
            self._pressed.add(button)
            self._bus.press(button)

        for button in sorted((down & previous) & _REPEAT_BUTTONS, key=lambda btn: btn.value):
            if self._previous is not down:
                return
            if now >= self._repeat_next.get(button, math.inf):
                self._repeat_next[button] = now + _REPEAT_INTERVAL_S
                self._bus.press(button)
