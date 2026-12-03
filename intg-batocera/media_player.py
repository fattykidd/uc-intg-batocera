"""
Media player entity for the Batocera box.

Shows whether the box is off, idle or playing, and what is playing, and
turns it on and off. Pause, stop and the game browser come in later steps.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from typing import Any

import ucapi
from const import DeviceConfig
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
]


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
                case _:
                    _LOG.warning("Command %s is not supported yet", cmd_id)
                    return ucapi.StatusCodes.NOT_IMPLEMENTED
        except BatoceraCommandError as err:
            _LOG.error("Command %s failed: %s", cmd_id, err)
            return err.status
        return ucapi.StatusCodes.OK
