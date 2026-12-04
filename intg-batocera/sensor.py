"""
Sensor entities for the Batocera box: game, system, session start, playtime today.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from const import DeviceConfig
from device import BatoceraDevice
from ucapi import EntityTypes, sensor
from ucapi_framework import create_entity_id
from ucapi_framework.entities import SensorEntity

_LOG = logging.getLogger(__name__)

NOT_PLAYING = "Not playing"


@dataclass(frozen=True)
class SensorSpec:
    """What one sensor shows and how it reads it from the device."""

    key: str
    name: str
    device_class: sensor.DeviceClasses
    value: Callable[[BatoceraDevice], Any]
    """Returns the value to show, or None when there is nothing to show."""
    options: dict[str, Any] | None = None


def _game(device: BatoceraDevice) -> str:
    """Return the running game's name."""
    return device.status.game if device.in_game else NOT_PLAYING


def _system(device: BatoceraDevice) -> str:
    """Return the running game's system, by its full name."""
    return device.catalog.full_name(device.status.system) if device.in_game else NOT_PLAYING


def _session_start(device: BatoceraDevice) -> str | None:
    """Return when the running game started, as an RFC 3339 time."""
    return device.status.started_at if device.in_game and device.status.started_at else None


def _playtime_today(device: BatoceraDevice) -> int:
    """Return the minutes played today, the running game included."""
    return device.playtime_minutes


SENSORS = [
    SensorSpec("game", "Game", sensor.DeviceClasses.CUSTOM, _game),
    SensorSpec("system", "System", sensor.DeviceClasses.CUSTOM, _system),
    SensorSpec("session_start", "Session start", sensor.DeviceClasses.TIMESTAMP, _session_start),
    SensorSpec(
        "playtime_today",
        "Playtime today",
        sensor.DeviceClasses.DURATION,
        _playtime_today,
        {sensor.Options.NATIVE_UNIT: "min", sensor.Options.DECIMALS: 0},
    ),
]
"""The sensors every box gets."""


class BatoceraSensor(SensorEntity):
    """One sensor of a Batocera box, following the device's updates."""

    def __init__(self, config_device: DeviceConfig, device_instance: BatoceraDevice, spec: SensorSpec):
        """Create the sensor described by spec."""
        self._device = device_instance
        self._spec = spec
        entity_id = create_entity_id(EntityTypes.SENSOR, config_device.identifier, spec.key)
        _LOG.debug("Initializing sensor entity: %s", entity_id)
        super().__init__(
            entity_id,
            f"{config_device.name} {spec.name}",
            [],
            self._attributes(),
            device_class=spec.device_class,
            options=spec.options,
        )
        self.subscribe_to_device(device_instance)

    async def sync_state(self) -> None:
        """Push the sensor's current value to the Remote."""
        self.update(self._attributes())

    def _attributes(self) -> dict[str, Any]:
        """Return the sensor's state and value; unknown when there is nothing to show."""
        value = self._spec.value(self._device)
        if value is None:
            return {sensor.Attributes.STATE: sensor.States.UNKNOWN}
        return {sensor.Attributes.STATE: sensor.States.ON, sensor.Attributes.VALUE: value}


def create_sensors(config_device: DeviceConfig, device_instance: BatoceraDevice) -> list[BatoceraSensor]:
    """Create every sensor for one box; the driver calls this for each configured box."""
    return [BatoceraSensor(config_device, device_instance, spec) for spec in SENSORS]
