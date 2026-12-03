"""
Media player entity for the Batocera box.

Shows whether the box is off, idle, playing or paused, and what is playing.
Turns the box on and off, stops games, and sends the in-game hotkeys: from
the Remote's own buttons, and as simple commands to map to any button in an
activity. The game browser comes in a later step.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from typing import Any

import ucapi
from const import DeviceConfig, Hotkey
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
]

BUTTON_HOTKEYS: dict[str, Hotkey] = {
    media_player.Commands.PLAY_PAUSE: Hotkey.PAUSE,
    media_player.Commands.MENU: Hotkey.MENU,
    media_player.Commands.REWIND: Hotkey.REWIND,
    media_player.Commands.FAST_FORWARD: Hotkey.FAST_FORWARD,
    media_player.Commands.FUNCTION_RED: Hotkey.SAVE_STATE,
    media_player.Commands.FUNCTION_GREEN: Hotkey.RESTORE_STATE,
    media_player.Commands.FUNCTION_YELLOW: Hotkey.PREVIOUS_SLOT,
    media_player.Commands.FUNCTION_BLUE: Hotkey.NEXT_SLOT,
}
"""The Remote's standard buttons and the in-game action each one sends."""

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
"""Named commands offered for mapping to any button in an activity."""

STOP_GAME = "STOP_GAME"
"""Simple command that quits the running game, like the stop button."""


class BatoceraMediaPlayer(MediaPlayerEntity):
    """The Batocera box as a media player on the Remote."""

    def __init__(self, config_device: DeviceConfig, device_instance: BatoceraDevice):
        """Create the entity and follow the device's updates."""
        self._device = device_instance
        entity_id = create_entity_id(EntityTypes.MEDIA_PLAYER, config_device.identifier)
        _LOG.debug("Initializing media player entity: %s", entity_id)

        super().__init__(
            entity_id,
            config_device.name,
            FEATURES,
            attributes={Attributes.STATE: device_instance.state},
            device_class=DeviceClasses.SET_TOP_BOX,
            options={media_player.Options.SIMPLE_COMMANDS: [*SIMPLE_COMMAND_HOTKEYS, STOP_GAME]},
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
        device = self._device
        try:
            match cmd_id:
                case media_player.Commands.ON:
                    await device.power_on()
                case media_player.Commands.OFF:
                    await device.power_off()
                case media_player.Commands.TOGGLE:
                    if device.state in (media_player.States.OFF, media_player.States.UNKNOWN):
                        await device.power_on()
                    else:
                        await device.power_off()
                case _ if cmd_id in (media_player.Commands.STOP, STOP_GAME):
                    await device.stop_game()
                case _ if cmd_id in BUTTON_HOTKEYS:
                    await device.send_hotkey(BUTTON_HOTKEYS[cmd_id])
                case _ if cmd_id in SIMPLE_COMMAND_HOTKEYS:
                    await device.send_hotkey(SIMPLE_COMMAND_HOTKEYS[cmd_id])
                case _:
                    _LOG.warning("Command %s is not supported yet", cmd_id)
                    return ucapi.StatusCodes.NOT_IMPLEMENTED
        except BatoceraCommandError as err:
            _LOG.error("Command %s failed: %s", cmd_id, err)
            return err.status
        return ucapi.StatusCodes.OK
