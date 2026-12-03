"""
Constants for the Batocera integration.

Holds the saved device configuration and the fixed names from the
ha-batocera MQTT protocol (https://github.com/vjt/ha-batocera,
docs/internals.md), so every topic and request op is spelled in one place.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from dataclasses import dataclass
from enum import StrEnum

DEFAULT_MQTT_PORT = 1883
DEFAULT_TOPIC_PREFIX = "batocera"
DEFAULT_DEVICE_NAME = "batocera"
DEFAULT_COVER_HTTP_PORT = 9082

REQUEST_TIMEOUT = 10.0
"""Seconds to wait for the box to answer a request on resp/<id>."""


@dataclass
class DeviceConfig:
    """Configuration saved for one Batocera box after setup."""

    identifier: str
    """Unique id for this box, built from the topic prefix and device name."""

    name: str
    """Friendly name shown on the Remote."""

    broker_host: str
    """MQTT broker address, e.g. the Home Assistant box's IP."""

    broker_port: int = DEFAULT_MQTT_PORT
    """MQTT broker port."""

    broker_username: str = ""
    """Broker login for this integration, e.g. uc-batocera."""

    broker_password: str = ""
    """Password for that login."""

    device_name: str = DEFAULT_DEVICE_NAME
    """The box's device= value from ha-batocera.conf."""

    topic_prefix: str = DEFAULT_TOPIC_PREFIX
    """The box's topic_prefix= value; batocera unless changed."""

    @property
    def base_topic(self) -> str:
        """Topic root for this box, e.g. batocera/batocera."""
        return f"{self.topic_prefix}/{self.device_name}"


class Topic(StrEnum):
    """Topics under the box's base topic, as published by the helper."""

    AVAILABILITY = "availability"
    STATE = "state"
    GAME = "game"
    SYSTEM = "system"
    EMULATOR = "emulator"
    STARTED_AT = "started_at"
    GAME_ID = "game_id"
    COVER = "cover"
    LAST_SESSION = "last_session"
    NETWORK = "network"
    CATALOG_INDEX = "catalog/index"
    CATALOG_SYSTEM = "catalog/system"
    CATALOG_LOGO = "catalog/logo"
    CMD = "cmd"
    REQ = "req"
    RESP = "resp"


class BoxState(StrEnum):
    """Values of the state topic."""

    PLAYING = "playing"
    IDLE = "idle"
    OFF = "off"


class Availability(StrEnum):
    """Values of the availability topic."""

    ONLINE = "online"
    OFFLINE = "offline"


class Command(StrEnum):
    """Payloads accepted on the cmd topic."""

    STOP = "stop"


class RequestOp(StrEnum):
    """Request ops sent as JSON on the req topic."""

    LAUNCH = "launch"
    SHUTDOWN = "shutdown"
    COVER = "cover"
    REFRESH = "refresh"


class RequestError(StrEnum):
    """Error codes the box can return on resp/<id>."""

    BAD_REQUEST = "bad_request"
    UNKNOWN_GAME = "unknown_game"
    NO_COVER = "no_cover"
    LOCKED = "locked"
    BUSY = "busy"
    NOT_PLAYING = "not_playing"
    ES_UNREACHABLE = "es_unreachable"
    SHUTTING_DOWN = "shutting_down"
    FAILED = "failed"