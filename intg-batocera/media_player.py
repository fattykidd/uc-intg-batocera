"""
Media player entity for the Batocera box.

Shows whether the box is off, idle or playing, and what is playing. Power,
stop and the game browser are added in later steps.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from typing import Any

import ucapi
from const import DeviceConfig
from device import BatoceraDevice
from ucapi import EntityTypes, media_player
from ucapi.media_player import Attributes, DeviceClasses
from ucapi_framework import MediaPlayerEntity, create_entity_id

_LOG = logging.getLogger(__name__)

FEATURES = [
    media_player.Features.MEDIA_TITLE,
    media_player.Features.MEDIA_ARTIST,
    media_player.Features.MEDIA_IMAGE_URL,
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
        """Handle a command from the Remote; none are supported yet."""
        _LOG.warning("Command %s %s is not supported yet", cmd_id, params or "")
        return ucapi.StatusCodes.NOT_IMPLEMENTED
