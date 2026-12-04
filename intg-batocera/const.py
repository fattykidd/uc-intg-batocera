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
DEFAULT_SSH_USERNAME = "root"

REQUEST_TIMEOUT = 10.0
"""Seconds to wait for the box to answer a request on resp/<id>."""

SSH_TIMEOUT = 10.0
"""Seconds allowed for an SSH command on the box, connecting included."""

WOL_PORT = 9
"""UDP port for Wake-on-LAN magic packets."""

SLEEP_COMMAND = "sync && nohup sh -c 'sleep 1; sync; pm-suspend' >/dev/null 2>&1 &"
"""
Puts the box to sleep a second after the SSH session has returned.

Everything waiting to be written goes to disk first, twice over, so a box that
loses power while asleep starts up like one that was shut down: nothing on its
disk is half-written.
"""


LAUNCH_WAKE_TIMEOUT = 120.0
"""Seconds a launch waits for a box it has just woken to be ready."""

SSH_KEEPALIVE = 15
"""Seconds between SSH keepalives, so a box that went to sleep is noticed."""


class Connection(StrEnum):
    """How the driver reaches the box."""

    MQTT = "mqtt"
    """Through vjt's ha-batocera helper and an MQTT broker."""

    ES = "es"
    """Over SSH alone, through EmulationStation's web API on the box."""


class PowerOffMode(StrEnum):
    """What the power button does when the box is on."""

    SHUTDOWN = "shutdown"
    SLEEP = "sleep"


@dataclass
class DeviceConfig:
    """Configuration saved for one Batocera box after setup."""

    identifier: str
    """Unique id for this box, built from how it is reached and its device name."""

    name: str
    """Friendly name shown on the Remote."""

    broker_host: str = ""
    """MQTT broker address, e.g. the Home Assistant box's IP; unused over SSH alone."""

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

    box_host: str = ""
    """The box's IP address or host name, for SSH; the helper does not report it."""

    ssh_username: str = DEFAULT_SSH_USERNAME
    """SSH user on the box; Batocera uses root."""

    ssh_password: str = ""
    """SSH password; empty turns off everything that needs SSH."""

    power_off_mode: str = PowerOffMode.SHUTDOWN
    """What the power button does: shut down, or sleep (needs SSH)."""

    connection: str = Connection.MQTT
    """How the box is reached: through ha-batocera and MQTT, or over SSH alone."""

    @property
    def peer_host(self) -> str:
        """Return the address the driver talks to: the broker, or the box itself over SSH."""
        return self.box_host if self.connection == Connection.ES else self.broker_host

    @property
    def ssh_enabled(self) -> bool:
        """Tell whether SSH to the box is set up."""
        return bool(self.box_host and self.ssh_password)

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
    PAUSED = "paused"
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


class Switch(StrEnum):
    """Values of on/off topics such as paused."""

    ON = "ON"
    OFF = "OFF"


class Hotkey(StrEnum):
    """
    In-game actions sent with Batocera's hotkeygen --send.

    The same actions as the controller's hotkey combos; names from Batocera's
    hotkeygen default_mapping.conf.
    """

    PAUSE = "pause"
    MENU = "menu"
    RESET = "reset"
    SAVE_STATE = "save_state"
    RESTORE_STATE = "restore_state"
    NEXT_SLOT = "next_slot"
    PREVIOUS_SLOT = "previous_slot"
    REWIND = "rewind"
    FAST_FORWARD = "fastforward"
    COIN = "coin"
    SCREENSHOT = "screenshot"
    NEXT_DISK = "next_disk"
    BEZELS = "bezels"

    @property
    def shell_command(self) -> str:
        """Return the command that sends this action on the box."""
        return f"hotkeygen --send {self.value}"


class MenuInput(StrEnum):
    """
    EmulationStation menu inputs, sent to its /input web call on the box itself.

    Sent from the box (over SSH) to localhost, which EmulationStation always
    accepts, so public web access can stay off. OK is b and back is a, matching
    Batocera's default Nintendo-style layout.
    """

    UP = "up"
    DOWN = "down"
    LEFT = "left"
    RIGHT = "right"
    OK = "b"
    BACK = "a"
    MAIN_MENU = "start"
    QUICK_MENU = "select"
    PAGE_UP = "pageup"
    PAGE_DOWN = "pagedown"

    @property
    def shell_command(self) -> str:
        """Return the command that presses this input on the box."""
        return f"curl -s -f -X POST http://localhost:1234/input -d {self.value}"


class Command(StrEnum):
    """Payloads accepted on the cmd topic."""

    STOP = "stop"


class RequestOp(StrEnum):
    """Request ops sent as JSON on the req topic."""

    LAUNCH = "launch"
    SHUTDOWN = "shutdown"
    COVER = "cover"
    PAUSE = "pause"
    REFRESH = "refresh"


class RequestError(StrEnum):
    """Error codes the box can return on resp/<id>."""

    BAD_REQUEST = "bad_request"
    UNKNOWN_GAME = "unknown_game"
    NO_COVER = "no_cover"
    LOCKED = "locked"
    BUSY = "busy"
    NOT_PLAYING = "not_playing"
    NOT_PAUSABLE = "not_pausable"
    ES_UNREACHABLE = "es_unreachable"
    SHUTTING_DOWN = "shutting_down"
    FAILED = "failed"
