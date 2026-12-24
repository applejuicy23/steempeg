"""Offscreen unit tests for Linux / Steam Deck SDL2 gamepad polling."""
from __future__ import annotations

import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from steempeg.input import deck_actions, linux_gamepad as lg
from steempeg.input.gamepad import DeckButton, GamepadBus


class _FakePad:
    def __init__(self, inst_id: int, name: str = "Steam Deck Controller") -> None:
        self.inst_id = inst_id
        self.name = name.encode("utf-8")
        self.attached = True
        self.buttons: set[int] = set()
        self.axes: dict[int, int] = {0: 0, 1: 0, 4: 0, 5: 0}


class _FakeSDL:
    def __init__(self, pads: list[_FakePad] | None = None) -> None:
        self.pads: list[_FakePad] = list(pads or [])
        self.hints: list[tuple[bytes, bytes]] = []
        self.events: list[str] = []
        self.closed: list[int] = []
        self.init_called = False
        self.quit_called = False
        self.updates = 0
        self.joystick_event_state: int | None = None
        self.controller_event_state: int | None = None

    def SDL_SetHint(self, name: bytes, value: bytes) -> int:
        self.hints.append((name, value))
        self.events.append(f"hint:{name.decode()}")
        return 1

    def SDL_InitSubSystem(self, flags: int) -> int:
        self.init_called = True
        self.events.append(f"init:{flags}")
        return 0

    def SDL_QuitSubSystem(self, flags: int) -> None:
        self.quit_called = True
        self.events.append(f"quit:{flags}")

    def SDL_GetError(self) -> bytes:
        return b""

    def SDL_JoystickEventState(self, state: int) -> int:
        self.joystick_event_state = state
        return state

    def SDL_GameControllerEventState(self, state: int) -> int:
        self.controller_event_state = state
        return state

    def SDL_GameControllerUpdate(self) -> None:
        self.updates += 1

    def SDL_NumJoysticks(self) -> int:
        return len(self.pads)

    def SDL_IsGameController(self, index: int) -> int:
        return 1 if 0 <= index < len(self.pads) else 0

    def SDL_JoystickGetDeviceInstanceID(self, index: int) -> int:
        return self.pads[index].inst_id

    def SDL_GameControllerOpen(self, index: int) -> _FakePad:
        return self.pads[index]

    def SDL_GameControllerClose(self, pad: _FakePad) -> None:
        self.closed.append(pad.inst_id)

    def SDL_GameControllerGetAttached(self, pad: _FakePad) -> int:
        return 1 if pad.attached else 0

    def SDL_GameControllerName(self, pad: _FakePad) -> bytes:
        return pad.name

    def SDL_GameControllerGetButton(self, pad: _FakePad, code: int) -> int:
        return 1 if code in pad.buttons else 0

    def SDL_GameControllerGetAxis(self, pad: _FakePad, axis: int) -> int:
        return pad.axes.get(axis, 0)


class _Clock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class LinuxGamepadTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._app = QApplication.instance() or QApplication([])

    def _make(self, sdl: _FakeSDL, clock: _Clock | None = None):
        bus = GamepadBus()
        pressed: list[DeckButton] = []
        released: list[DeckButton] = []
        bus.button_pressed.connect(pressed.append)
        bus.button_released.connect(released.append)
        clk = clock or _Clock()
        gp = lg.LinuxGamepad(self._app, bus, clock=clk)
        return gp, bus, pressed, released, clk

    def test_hints_set_before_init_and_clean_stop(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        gp, _bus, _pressed, _released, _clk = self._make(sdl)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            self.assertEqual(
                sdl.hints,
                [
                    (b"SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS", b"1"),
                    (b"SDL_GAMECONTROLLER_USE_BUTTON_LABELS", b"0"),
                ],
            )
            self.assertLess(
                sdl.events.index("hint:SDL_JOYSTICK_ALLOW_BACKGROUND_EVENTS"),
                sdl.events.index(f"init:{lg._GAMECONTROLLER}"),
            )
            self.assertEqual(sdl.joystick_event_state, 0)
            self.assertEqual(sdl.controller_event_state, 0)
            gp._poll()
            gp.stop()
        self.assertEqual(sdl.closed, [1])
        self.assertTrue(sdl.quit_called)

    def test_buttons_triggers_hysteresis_and_guide_ignored(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        gp, _bus, pressed, released, _clk = self._make(sdl)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()  # initial baseline

            # Face, view, menu, L3/R3, shoulders, dpad + GUIDE(5) + extra(15) ignored.
            pad.buttons = {0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15}
            gp._poll()
            self.assertEqual(
                set(pressed),
                set(lg._BUTTONS.values()),
            )
            self.assertNotIn(DeckButton.STEAM, pressed)
            self.assertNotIn(DeckButton.QAM, pressed)
            pressed.clear()
            pad.buttons.clear()
            gp._poll()
            self.assertEqual(set(released), set(lg._BUTTONS.values()))
            released.clear()

            # Trigger hysteresis: 17000 doesn't engage, 18500 engages, 13000 holds, 11000 releases.
            pad.axes[4] = 17000
            pad.axes[5] = 18500
            gp._poll()
            self.assertEqual(pressed, [DeckButton.R2])
            pressed.clear()
            pad.axes[5] = 13000
            gp._poll()
            self.assertEqual(released, [])
            pad.axes[5] = 11000
            gp._poll()
            self.assertEqual(released, [DeckButton.R2])
            gp.stop()

    def test_left_stick_navigation_hysteresis_and_dominant_axis(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        gp, _bus, pressed, released, _clk = self._make(sdl)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()

            # Diagonal with |ly| > |lx| picks vertical only (DPAD_DOWN).
            pad.axes[0] = 20000
            pad.axes[1] = 28000
            gp._poll()
            self.assertEqual(pressed, [DeckButton.DPAD_DOWN])
            pressed.clear()

            # Hysteresis keeps DPAD_DOWN active at 13000.
            pad.axes[0] = 0
            pad.axes[1] = 13000
            gp._poll()
            self.assertEqual(released, [])

            # Drops below 12000 -> release.
            pad.axes[1] = 11500
            gp._poll()
            self.assertEqual(released, [DeckButton.DPAD_DOWN])
            released.clear()

            # Horizontal tie favors horizontal (DPAD_LEFT).
            pad.axes[0] = -22000
            pad.axes[1] = -22000
            gp._poll()
            self.assertEqual(pressed, [DeckButton.DPAD_LEFT])
            gp.stop()

    def test_hold_to_repeat_directions_only(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        clk = _Clock(10.0)
        gp, _bus, pressed, released, clk = self._make(sdl, clk)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()

            # Hold DPAD_DOWN and A/MENU/L1 simultaneously.
            pad.buttons = {0, 6, 9, 12}
            gp._poll()
            self.assertEqual(set(pressed), {DeckButton.A, DeckButton.MENU, DeckButton.L1, DeckButton.DPAD_DOWN})
            pressed.clear()

            # Before 0.38s delay -> no repeat.
            clk.advance(0.30)
            gp._poll()
            self.assertEqual(pressed, [])

            # At 0.38s -> DPAD_DOWN repeats once; A/MENU/L1 do not.
            clk.advance(0.08)
            gp._poll()
            self.assertEqual(pressed, [DeckButton.DPAD_DOWN])
            pressed.clear()

            # Next interval 0.105s -> repeats again.
            clk.advance(0.11)
            gp._poll()
            self.assertEqual(pressed, [DeckButton.DPAD_DOWN])
            pressed.clear()

            # Release clears repeat timer.
            pad.buttons.clear()
            gp._poll()
            self.assertEqual(set(released), {DeckButton.A, DeckButton.MENU, DeckButton.L1, DeckButton.DPAD_DOWN})
            self.assertEqual(gp._repeat_next, {})
            gp.stop()

    def test_multi_controller_live_hotplug_and_disconnect(self) -> None:
        pad0 = _FakePad(10, "Deck Built-in")
        pad1 = _FakePad(20, "Xbox Bluetooth")
        sdl = _FakeSDL([pad0])
        clk = _Clock(1.0)
        gp, _bus, pressed, _released, clk = self._make(sdl, clk)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()  # opens pad0, baseline

            # Plug in pad1 while pad0 is still connected.
            sdl.pads.append(pad1)
            pad1.buttons = {0}  # A
            clk.advance(0.8)  # past _DISCOVERY_S
            gp._poll()
            self.assertIn(10, gp._pads)
            self.assertIn(20, gp._pads)
            self.assertEqual(pressed, [DeckButton.A])
            pressed.clear()

            # Disconnect pad0; pad1 continues driving input.
            pad0.attached = False
            sdl.pads.remove(pad0)
            pad1.buttons = {0, 1}  # B newly pressed
            clk.advance(0.8)
            gp._poll()
            self.assertNotIn(10, gp._pads)
            self.assertIn(20, gp._pads)
            self.assertIn(10, sdl.closed)
            self.assertEqual(pressed, [DeckButton.B])
            gp.stop()

    def test_focus_loss_and_return_ignore_held_buttons(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        gp, _bus, pressed, released, _clk = self._make(sdl)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()
            pad.buttons = {0}  # A
            gp._poll()
            self.assertEqual(pressed, [DeckButton.A])
            pressed.clear()

            # Lose focus -> releases A and stops timer.
            gp._focus_changed(Qt.ApplicationState.ApplicationInactive)
            self.assertEqual(released, [DeckButton.A])
            self.assertFalse(gp._timer.isActive())

            # Return focus while A is still held -> first poll ignores it.
            gp._focus_changed(Qt.ApplicationState.ApplicationActive)
            gp._poll()
            self.assertEqual(pressed, [])

            # Releasing and pressing again fires normally.
            pad.buttons.clear()
            gp._poll()
            pad.buttons = {0}
            gp._poll()
            self.assertEqual(pressed, [DeckButton.A])
            gp.stop()

    def test_reentrant_release_during_signals_is_safe(self) -> None:
        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        gp, bus, pressed, _released, _clk = self._make(sdl)

        def on_release(_btn: DeckButton) -> None:
            gp._release_buttons()

        bus.button_released.connect(on_release)
        with mock.patch.object(lg, "_load_sdl", return_value=sdl):
            gp.set_enabled(True)
            gp._poll()
            pad.buttons = {0, 1}
            gp._poll()
            self.assertEqual(set(pressed), {DeckButton.A, DeckButton.B})

            # Releasing both while first release calls _release_buttons() must not raise KeyError.
            pad.buttons.clear()
            gp._poll()
            self.assertEqual(gp._pressed, set())
            gp.stop()

    def test_end_to_end_dispatch_with_deck_actions(self) -> None:
        class _DummyApp:
            def __init__(self) -> None:
                self.played = 0
                self.skipped = 0

            def load_user_settings(self) -> dict:
                return {"deck_controls": True, "deck_controls_style": "actions"}

            def toggle_play(self) -> None:
                self.played += 1

            def skip_forward(self) -> None:
                self.skipped += 1

        pad = _FakePad(1)
        sdl = _FakeSDL([pad])
        app = _DummyApp()
        bus = GamepadBus()
        with (
            mock.patch.object(deck_actions, "gamepad_bus", return_value=bus),
            mock.patch("steempeg.input.deck_navigation.install_deck_popup_hold"),
            mock.patch.object(deck_actions, "_install_front_memory"),
            mock.patch.object(lg, "_load_sdl", return_value=sdl),
        ):
            deck_actions.install_deck_actions(app)
            gp = app._linux_gamepad
            gp._poll()
            pad.buttons = {0, 10}  # A + R1
            gp._poll()
            gp.stop()

        self.assertEqual(app.played, 1)
        self.assertEqual(app.skipped, 1)


if __name__ == "__main__":
    unittest.main()
