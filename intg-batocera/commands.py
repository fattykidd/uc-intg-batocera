"""
Named commands shared by the Batocera entities.

One table from a command name, such as SAVE_STATE or UP, to the device call
that carries it out. The media player offers these as simple commands for
activities; the remote entity uses them for its buttons and on-screen pages.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from collections.abc import Awaitable, Callable
from functools import partial

from const import Hotkey, MenuInput
from device import BatoceraDevice
from ucapi import media_player

Action = Callable[[], Awaitable[None]]
"""A device call with nothing left to fill in."""

HOTKEY_COMMANDS: dict[str, Hotkey] = {
    "EMULATOR_MENU": Hotkey.MENU,
    "RESET": Hotkey.RESET,
    "SAVE_STATE": Hotkey.SAVE_STATE,
    "LOAD_STATE": Hotkey.RESTORE_STATE,
    "NEXT_SLOT": Hotkey.NEXT_SLOT,
    "PREVIOUS_SLOT": Hotkey.PREVIOUS_SLOT,
    "REWIND": Hotkey.REWIND,
    "FAST_FORWARD": Hotkey.FAST_FORWARD,
    "INSERT_COIN": Hotkey.COIN,
    "SCREENSHOT": Hotkey.SCREENSHOT,
    "NEXT_DISC": Hotkey.NEXT_DISK,
    "TOGGLE_BEZELS": Hotkey.BEZELS,
}
"""In-game commands, sent with hotkeygen."""

MENU_INPUT_COMMANDS: dict[str, MenuInput] = {
    "UP": MenuInput.UP,
    "DOWN": MenuInput.DOWN,
    "LEFT": MenuInput.LEFT,
    "RIGHT": MenuInput.RIGHT,
    "OK": MenuInput.OK,
    "BACK": MenuInput.BACK,
    "MAIN_MENU": MenuInput.MAIN_MENU,
    "QUICK_MENU": MenuInput.QUICK_MENU,
    "PAGE_UP": MenuInput.PAGE_UP,
    "PAGE_DOWN": MenuInput.PAGE_DOWN,
}
"""EmulationStation menu commands, sent to its /input on the box."""

STOP_GAME = "STOP_GAME"
"""Quits the running game cleanly."""

PAUSE = "PAUSE"
"""Pauses or resumes the game, through the helper so its paused status stays right."""

MENU = "MENU"
"""The emulator's menu in a game, EmulationStation's main menu outside one."""

COMMAND_NAMES: list[str] = [PAUSE, *HOTKEY_COMMANDS, *MENU_INPUT_COMMANDS, STOP_GAME, MENU]
"""Every named command, in the order they are listed on the Remote."""


def named_actions(device: BatoceraDevice) -> dict[str, Action]:
    """Return the device call behind every named command."""
    actions: dict[str, Action] = {
        PAUSE: device.toggle_pause,
        STOP_GAME: device.stop_game,
        MENU: partial(open_menu, device),
    }
    for name, hotkey in HOTKEY_COMMANDS.items():
        actions[name] = partial(device.send_hotkey, hotkey)
    for name, menu_input in MENU_INPUT_COMMANDS.items():
        actions[name] = partial(device.send_menu_input, menu_input)
    return actions


async def open_menu(device: BatoceraDevice) -> None:
    """Open the emulator's menu in a game, or EmulationStation's main menu outside one."""
    if device.in_game:
        await device.send_hotkey(Hotkey.MENU)
    else:
        await device.send_menu_input(MenuInput.MAIN_MENU)


async def toggle_power(device: BatoceraDevice) -> None:
    """Turn the box on when it is off, and off otherwise."""
    if device.state in (media_player.States.OFF, media_player.States.UNKNOWN):
        await device.power_on()
    else:
        await device.power_off()
