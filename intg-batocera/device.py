"""
Batocera box, as seen through the ha-batocera helper on the MQTT broker.

The driver never talks to the box directly. It keeps one connection to the
broker, listens to everything under the box's base topic, and turns the
helper's retained messages into the state the entities show.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import json
import logging
from asyncio import AbstractEventLoop
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import aiomqtt
from const import Availability, BoxState, DeviceConfig, Topic
from covers import cover_server
from ucapi import media_player
from ucapi_framework import BaseConfigManager, PersistentConnectionDevice
from ucapi_framework.helpers import MediaPlayerAttributes

_LOG = logging.getLogger(__name__)

KEEPALIVE = 30
"""Seconds between MQTT pings, so a dead broker is noticed within a minute."""

BACKOFF_MAX = 60.0
"""Longest wait, in seconds, between reconnection attempts."""


@dataclass
class BoxStatus:
    """Everything the helper has told us about the box so far."""

    availability: str = ""
    state: str = ""
    game: str = ""
    system: str = ""
    emulator: str = ""
    started_at: str = ""
    game_id: str = ""
    network: dict[str, Any] = field(default_factory=dict)
    system_names: dict[str, str] = field(default_factory=dict)
    """Short system name to full name, from catalog/index."""

    @property
    def system_full_name(self) -> str:
        """Return the running system's full name, or its short name if unknown."""
        return self.system_names.get(self.system, self.system)


class BatoceraDevice(PersistentConnectionDevice):
    """One Batocera box, followed through its ha-batocera topics."""

    def __init__(
        self,
        device_config: DeviceConfig,
        loop: AbstractEventLoop | None,
        config_manager: BaseConfigManager | None = None,
        driver=None,
    ) -> None:
        """Set up the device; the connection starts when the framework calls connect()."""
        super().__init__(
            device_config=device_config,
            loop=loop,
            backoff_max=BACKOFF_MAX,
            config_manager=config_manager,
            driver=driver,
        )
        self._config: DeviceConfig = device_config
        self._exit_stack: AsyncExitStack | None = None
        self.status = BoxStatus()

    # =========================================================================
    # Identity
    # =========================================================================

    @property
    def identifier(self) -> str:
        """Return the device identifier."""
        return self._config.identifier

    @property
    def name(self) -> str:
        """Return the device name."""
        return self._config.name

    @property
    def address(self) -> str | None:
        """Return the broker address; the box itself is never contacted."""
        return self._config.broker_host

    @property
    def log_id(self) -> str:
        """Return a short name for log lines."""
        return self.name or self.identifier

    # =========================================================================
    # State for the entities
    # =========================================================================

    @property
    def state(self) -> media_player.States:
        """Return the media player state for the box."""
        status = self.status
        if not status.availability and not status.state:
            return media_player.States.UNKNOWN
        if status.availability == Availability.OFFLINE:
            return media_player.States.OFF
        match status.state:
            case BoxState.PLAYING:
                return media_player.States.PLAYING
            case BoxState.IDLE:
                return media_player.States.ON
            case BoxState.OFF:
                return media_player.States.OFF
        return media_player.States.UNKNOWN

    def get_device_attributes(self, entity_id: str) -> MediaPlayerAttributes:
        """Return the media player's attributes; empty text clears a field."""
        playing = self.state == media_player.States.PLAYING
        return MediaPlayerAttributes(
            STATE=self.state,
            MEDIA_TITLE=self.status.game if playing else "",
            MEDIA_ARTIST=self.status.system_full_name if playing else "",
            MEDIA_IMAGE_URL=cover_server.now_playing_url(self.identifier, self._config.broker_host) if playing else "",
        )

    # =========================================================================
    # Connection
    # =========================================================================

    async def establish_connection(self) -> aiomqtt.Client:
        """Connect to the broker and subscribe to everything the box publishes."""
        stack = AsyncExitStack()
        client = await stack.enter_async_context(
            aiomqtt.Client(
                hostname=self._config.broker_host,
                port=self._config.broker_port,
                username=self._config.broker_username or None,
                password=self._config.broker_password or None,
                identifier=f"uc-intg-batocera-{self.identifier}",
                keepalive=KEEPALIVE,
            )
        )
        self._exit_stack = stack
        await client.subscribe(f"{self._config.base_topic}/#", qos=1)
        _LOG.info(
            "[%s] Listening on %s/# at %s:%s",
            self.log_id,
            self._config.base_topic,
            self._config.broker_host,
            self._config.broker_port,
        )
        return client

    async def maintain_connection(self) -> None:
        """Handle messages until the broker connection drops."""
        async for message in self._connection.messages:
            self._handle_message(str(message.topic), message.payload)

    async def close_connection(self) -> None:
        """Leave the broker cleanly."""
        if self._exit_stack is not None:
            stack, self._exit_stack = self._exit_stack, None
            try:
                await stack.aclose()
            except aiomqtt.MqttError as err:
                _LOG.debug("[%s] Broker was already gone: %s", self.log_id, err)

    # =========================================================================
    # Messages from the box
    # =========================================================================

    def _handle_message(self, topic: str, payload: Any) -> None:
        """Store one message from the helper and tell the entities."""
        prefix = f"{self._config.base_topic}/"
        if not topic.startswith(prefix):
            return
        subtopic = topic.removeprefix(prefix)
        raw = payload if isinstance(payload, (bytes, bytearray)) else b""

        if subtopic == Topic.COVER:
            cover_server.set_now_playing(self.identifier, bytes(raw))
            _LOG.debug("[%s] cover: %d bytes", self.log_id, len(raw))
        elif subtopic.startswith((f"{Topic.CATALOG_SYSTEM}/", f"{Topic.CATALOG_LOGO}/")):
            _LOG.debug("[%s] %s: %d bytes", self.log_id, subtopic, len(raw))
            return
        else:
            text = raw.decode(errors="replace")
            _LOG.debug("[%s] %s: %s", self.log_id, subtopic, _shorten(text))
            if not self._apply_text(subtopic, text):
                return

        self.push_update()

    def _apply_text(self, subtopic: str, text: str) -> bool:
        """Apply a text message; return True when entity state may have changed."""
        status = self.status
        match subtopic:
            case Topic.AVAILABILITY:
                status.availability = text
            case Topic.STATE:
                status.state = text
            case Topic.GAME:
                status.game = text
            case Topic.SYSTEM:
                status.system = text
            case Topic.EMULATOR:
                status.emulator = text
            case Topic.STARTED_AT:
                status.started_at = text
            case Topic.GAME_ID:
                status.game_id = text
            case Topic.NETWORK:
                status.network = _json_object(text)
            case Topic.CATALOG_INDEX:
                status.system_names = {
                    entry["name"]: entry.get("fullname") or entry["name"]
                    for entry in _json_list(text)
                    if isinstance(entry, dict) and "name" in entry
                }
            case _:
                return False
        return True


def _shorten(text: str, limit: int = 120) -> str:
    """Cut long payloads down for the log."""
    return text if len(text) <= limit else f"{text[:limit]}… ({len(text)} chars)"


def _json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object, or return an empty dict."""
    try:
        value = json.loads(text) if text else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _json_list(text: str) -> list[Any]:
    """Parse a JSON list, or return an empty list."""
    try:
        value = json.loads(text) if text else []
    except ValueError:
        return []
    return value if isinstance(value, list) else []
