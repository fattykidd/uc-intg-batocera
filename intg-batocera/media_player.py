"""
Media player entity for the Batocera box.

Shows whether the box is off, idle, playing or paused, and what is playing.
Turns the box on and off, stops games, sends the in-game hotkeys, and drives
EmulationStation's menus with the d-pad: from the Remote's own media buttons,
and as named simple commands to map to any button in an activity. Browses the
box's games, with covers, and launches the one tapped.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from functools import partial
from typing import Any

import ucapi
from browser import browse, game_from_media_id
from commands import COMMAND_NAMES, Action, named_actions, open_menu, toggle_power
from const import DeviceConfig, Hotkey, MenuInput
from device import BatoceraDevice
from status import BatoceraCommandError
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
    media_player.Features.BROWSE_MEDIA,
    media_player.Features.PLAY_MEDIA,
]

BUTTON_HOTKEYS: dict[str, Hotkey] = {
    media_player.Commands.REWIND: Hotkey.REWIND,
    media_player.Commands.FAST_FORWARD: Hotkey.FAST_FORWARD,
    media_player.Commands.FUNCTION_RED: Hotkey.SAVE_STATE,
    media_player.Commands.FUNCTION_GREEN: Hotkey.RESTORE_STATE,
    media_player.Commands.FUNCTION_YELLOW: Hotkey.PREVIOUS_SLOT,
    media_player.Commands.FUNCTION_BLUE: Hotkey.NEXT_SLOT,
}
"""The Remote's standard media buttons and the in-game action each one sends."""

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
"""The Remote's standard media buttons and the EmulationStation key each one presses."""


class BatoceraMediaPlayer(MediaPlayerEntity):
    """The Batocera box as a media player on the Remote."""

    def __init__(self, config_device: DeviceConfig, device_instance: BatoceraDevice):
        """Create the entity and follow the device's updates."""
        self._device = device_instance
        self._actions = _build_actions(device_instance)
        entity_id = create_entity_id(EntityTypes.MEDIA_PLAYER, config_device.identifier)
        _LOG.debug("Initializing media player entity: %s", entity_id)

        super().__init__(
            entity_id,
            config_device.name,
            FEATURES,
            attributes={Attributes.STATE: device_instance.state},
            device_class=DeviceClasses.SET_TOP_BOX,
            options={media_player.Options.SIMPLE_COMMANDS: COMMAND_NAMES},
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
        if cmd_id == media_player.Commands.PLAY_MEDIA:
            return await self._play_media(params or {})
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

    async def browse(self, options: media_player.BrowseOptions) -> media_player.BrowseResults | ucapi.StatusCodes:
        """Answer a browse request from the Remote's media browser."""
        _LOG.debug("Browse %s, page %d", options.media_id or "root", options.paging.page)
        return browse(self._device, options)

    async def _play_media(self, params: dict[str, Any]) -> ucapi.StatusCodes:
        """Launch the game tapped in the browser."""
        game = game_from_media_id(str(params.get("media_id", "")))
        if game is None:
            _LOG.warning("Cannot play %s: not a game", params.get("media_id"))
            return ucapi.StatusCodes.BAD_REQUEST
        try:
            await self._device.launch_game(*game)
        except BatoceraCommandError as err:
            _LOG.error("Launching %s failed: %s", params.get("media_id"), err)
            return err.status
        return ucapi.StatusCodes.OK


def _build_actions(device: BatoceraDevice) -> dict[str, Action]:
    """Map every command the media player answers to the device call behind it."""
    actions = named_actions(device)
    actions.update(
        {
            media_player.Commands.ON: device.power_on,
            media_player.Commands.OFF: device.power_off,
            media_player.Commands.TOGGLE: partial(toggle_power, device),
            media_player.Commands.PLAY_PAUSE: device.toggle_pause,
            media_player.Commands.STOP: device.stop_game,
            media_player.Commands.MENU: partial(open_menu, device),
        }
    )
    for command, hotkey in BUTTON_HOTKEYS.items():
        actions[command] = partial(device.send_hotkey, hotkey)
    for command, menu_input in BUTTON_MENU_INPUTS.items():
        actions[command] = partial(device.send_menu_input, menu_input)
    return actions
