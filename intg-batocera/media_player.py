"""
Media player entity for the Batocera box.

Shows whether the box is off, idle, playing or paused, and what is playing.
Turns the box on and off, stops games, sends the in-game hotkeys, and drives
EmulationStation's menus with the d-pad: from the Remote's own buttons, and
as simple commands to map to any button in an activity. The game browser
comes in a later step.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any

import ucapi
from const import DeviceConfig, Hotkey, MenuInput
from device import BatoceraCommandError, BatoceraDevice
from ucapi import EntityTypes, media_player
from ucapi.media_player import Attributes, DeviceClasses
from ucapi_framework import MediaPlayerEntity, create_entity_id

_LOG = logging.getLogger(__name__)

FEATURES = [
    media_player.Features.MEDIA_TITLE,
    media_player.Features.MEDIA_ARTIST,
    media_player.Features.MEDIA_IMAGE_URL,
    media_player.Features.ON_OFF,
    media_player.Features.TOGGLE,
    media_player.Features.PLAY_PAUSE,
    media_player.Features.STOP,
    media_player.Features.REWIND,
    media_player.Features.FAST_FORWARD,
    media_player.Features.MENU,
    media_player.Features.COLOR_BUTTONS,
    media_player.Features.DPAD,
    media_player.Features.CONTEXT_MENU,
    media_player.Features.CHANNEL_SWITCHER,
]

BUTTON_HOTKEYS: dict[str, Hotkey] = {
    media_player.Commands.PLAY_PAUSE: Hotkey.PAUSE,
    media_player.Commands.REWIND: Hotkey.REWIND,
    media_player.Commands.FAST_FORWARD: Hotkey.FAST_FORWARD,
    media_player.Commands.FUNCTION_RED: Hotkey.SAVE_STATE,
    media_player.Commands.FUNCTION_GREEN: Hotkey.RESTORE_STATE,
    media_player.Commands.FUNCTION_YELLOW: Hotkey.PREVIOUS_SLOT,
    media_player.Commands.FUNCTION_BLUE: Hotkey.NEXT_SLOT,
}
"""The Remote's standard buttons and the in-game action each one sends."""

BUTTON_MENU_INPUTS: dict[str, MenuInput] = {
    media_player.Commands.CURSOR_UP: MenuInput.UP,
    media_player.Commands.CURSOR_DOWN: MenuInput.DOWN,
    media_player.Commands.CURSOR_LEFT: MenuInput.LEFT,
    media_player.Commands.CURSOR_RIGHT: MenuInput.RIGHT,
    media_player.Commands.CURSOR_ENTER: MenuInput.OK,
    media_player.Commands.BACK: MenuInput.BACK,
    media_player.Commands.CONTEXT_MENU: MenuInput.QUICK_MENU,
    media_player.Commands.CHANNEL_UP: MenuInput.PAGE_UP,
    media_player.Commands.CHANNEL_DOWN: MenuInput.PAGE_DOWN,
}
"""The Remote's standard buttons and the EmulationStation key each one presses."""

SIMPLE_COMMAND_HOTKEYS: dict[str, Hotkey] = {
    "PAUSE": Hotkey.PAUSE,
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
"""Named in-game commands offered for mapping to any button in an activity."""

SIMPLE_COMMAND_MENU_INPUTS: dict[str, MenuInput] = {
    "MAIN_MENU": MenuInput.MAIN_MENU,
    "QUICK_MENU": MenuInput.QUICK_MENU,
}
"""Named EmulationStation commands offered for mapping to any button."""

STOP_GAME = "STOP_GAME"
"""Simple command that quits the running game, like the stop button."""


class BatoceraMediaPlayer(MediaPlayerEntity):
    """The Batocera box as a media player on the Remote."""

    def __init__(self, config_device: DeviceConfig, device_instance: BatoceraDevice):
        """Create the entity and follow the device's updates."""
        self._device = device_instance
        self._actions = self._build_actions(device_instance)
        entity_id = create_entity_id(EntityTypes.MEDIA_PLAYER, config_device.identifier)
        _LOG.debug("Initializing media player entity: %s", entity_id)

        super().__init__(
            entity_id,
            config_device.name,
            FEATURES,
            attributes={Attributes.STATE: device_instance.state},
            device_class=DeviceClasses.SET_TOP_BOX,
            options={
                media_player.Options.SIMPLE_COMMANDS: [*SIMPLE_COMMAND_HOTKEYS, *SIMPLE_COMMAND_MENU_INPUTS, STOP_GAME]
            },
            cmd_handler=self.handle_command,
        )
        self.subscribe_to_device(device_instance)

    async def sync_state(self) -> None:
        """Push the box's current state to the Remote."""
        self.update(self._device.get_device_attributes(self.id))

    async def handle_command(
        self,
        _entity: MediaPlayerEntity,
        cmd_id: str,
        params: dict[str, Any] | None,
        _: Any | None = None,
    ) -> ucapi.StatusCodes:
        """Carry out a command from the Remote."""
        _LOG.debug("Command %s %s", cmd_id, params or "")
        action = self._actions.get(cmd_id)
        if action is None:
            _LOG.warning("Command %s is not supported yet", cmd_id)
            return ucapi.StatusCodes.NOT_IMPLEMENTED
        try:
            await action()
        except BatoceraCommandError as err:
            _LOG.error("Command %s failed: %s", cmd_id, err)
            return err.status
        return ucapi.StatusCodes.OK

    def _build_actions(self, device: BatoceraDevice) -> dict[str, Callable[[], Awaitable[None]]]:
        """Map every command this entity answers to the device call that carries it out."""
        actions: dict[str, Callable[[], Awaitable[None]]] = {
            media_player.Commands.ON: device.power_on,
            media_player.Commands.OFF: device.power_off,
            media_player.Commands.TOGGLE: self._toggle,
            media_player.Commands.STOP: device.stop_game,
            STOP_GAME: device.stop_game,
            media_player.Commands.MENU: self._menu,
        }
        for commands, send in (
            (BUTTON_HOTKEYS, device.send_hotkey),
            (SIMPLE_COMMAND_HOTKEYS, device.send_hotkey),
            (BUTTON_MENU_INPUTS, device.send_menu_input),
            (SIMPLE_COMMAND_MENU_INPUTS, device.send_menu_input),
        ):
            for command, key in commands.items():
                actions[command] = partial(send, key)
        return actions

    async def _toggle(self) -> None:
        """Turn the box on when it is off, and off otherwise."""
        if self._device.state in (media_player.States.OFF, media_player.States.UNKNOWN):
            await self._device.power_on()
        else:
            await self._device.power_off()

    async def _menu(self) -> None:
        """Open the emulator's menu in a game, or EmulationStation's main menu outside one."""
        if self._device.in_game:
            await self._device.send_hotkey(Hotkey.MENU)
        else:
            await self._device.send_menu_input(MenuInput.MAIN_MENU)
