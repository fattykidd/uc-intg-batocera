"""
Batocera box, as seen through the ha-batocera helper on the MQTT broker.

The driver never talks to the box directly. It keeps one connection to the
broker, listens to everything under the box's base topic, and turns the
helper's retained messages into the state the entities show.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import base64
import binascii
import json
import logging
import secrets
from asyncio import AbstractEventLoop
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from typing import Any

import aiomqtt
from catalog import Catalog
from const import (
    LAUNCH_WAKE_TIMEOUT,
    REQUEST_TIMEOUT,
    SLEEP_COMMAND,
    Availability,
    BoxState,
    Command,
    DeviceConfig,
    Hotkey,
    MenuInput,
    PowerOffMode,
    RequestError,
    RequestOp,
    Switch,
    Topic,
)
from covers import cover_server
from logos import render_logo_tile
from playtime import PlaytimeLog
from shell import BoxShell, BoxShellError
from ucapi import StatusCodes, media_player
from ucapi_framework import BaseConfigManager, PersistentConnectionDevice
from ucapi_framework.helpers import MediaPlayerAttributes
from wol import send_magic_packet

_LOG = logging.getLogger(__name__)

KEEPALIVE = 30
"""Seconds between MQTT pings, so a dead broker is noticed within a minute."""

BACKOFF_MAX = 60.0
"""Longest wait, in seconds, between reconnection attempts."""

TICK_SECONDS = 60
"""How often entities are refreshed during a game, so playtime keeps counting."""


class BatoceraCommandError(Exception):
    """A command could not be carried out; status is what the Remote is told."""

    def __init__(self, message: str, status: StatusCodes) -> None:
        """Keep the status code for the Remote."""
        super().__init__(message)
        self.status = status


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
    paused: bool = False
    network: dict[str, Any] = field(default_factory=dict)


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
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._shell = BoxShell()
        self.status = BoxStatus()
        self.catalog = Catalog()
        self._background: set[asyncio.Task[None]] = set()
        self._ticker: asyncio.Task[None] | None = None
        self.playtime = PlaytimeLog(self.identifier)
        cover_server.register_box(self.identifier, self.fetch_cover)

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
                return media_player.States.PAUSED if status.paused else media_player.States.PLAYING
            case BoxState.IDLE:
                return media_player.States.ON
            case BoxState.OFF:
                return media_player.States.OFF
        return media_player.States.UNKNOWN

    @property
    def in_game(self) -> bool:
        """Tell whether a game is running, paused or not."""
        return self.state in (media_player.States.PLAYING, media_player.States.PAUSED)

    @property
    def playtime_minutes(self) -> int:
        """Return the minutes played today, the running game included."""
        return self.playtime.minutes_today(self.status.started_at if self.in_game else None)

    def get_device_attributes(self, entity_id: str) -> MediaPlayerAttributes:
        """Return the media player's attributes; empty text clears a field."""
        playing = self.in_game
        return MediaPlayerAttributes(
            STATE=self.state,
            MEDIA_TITLE=self.status.game if playing else "",
            MEDIA_ARTIST=self.catalog.full_name(self.status.system) if playing else "",
            MEDIA_IMAGE_URL=cover_server.now_playing_url(self.identifier, self._config.broker_host) if playing else "",
        )

    # =========================================================================
    # Commands
    # =========================================================================

    async def power_on(self) -> None:
        """Wake the box with a Wake-on-LAN packet to the network card it reported."""
        mac = str(self.status.network.get("mac", ""))
        broadcast = str(self.status.network.get("broadcast", ""))
        if not mac or not broadcast:
            raise BatoceraCommandError("The box has not reported its network card yet", StatusCodes.SERVICE_UNAVAILABLE)
        try:
            send_magic_packet(mac, broadcast)
        except (ValueError, OSError) as err:
            raise BatoceraCommandError(f"Wake-on-LAN failed: {err}", StatusCodes.SERVER_ERROR) from err
        _LOG.info("[%s] Sent Wake-on-LAN to %s via %s", self.log_id, mac, broadcast)

    async def power_off(self) -> None:
        """Put the box to sleep over SSH, or shut it down through the helper."""
        if self._config.power_off_mode == PowerOffMode.SLEEP:
            if self._config.ssh_enabled:
                await self._run_on_box(SLEEP_COMMAND)
                await self._shell.close()
                _LOG.info("[%s] Box is going to sleep", self.log_id)
                return
            _LOG.warning("[%s] Sleep needs SSH, which is not set up: shutting down instead", self.log_id)
        await self._request(RequestOp.SHUTDOWN)
        _LOG.info("[%s] Box is shutting down", self.log_id)

    async def stop_game(self) -> None:
        """Quit the running game cleanly, through the helper."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        client = self._connection
        if client is None:
            raise BatoceraCommandError("Not connected to the broker", StatusCodes.SERVICE_UNAVAILABLE)
        try:
            await client.publish(f"{self._config.base_topic}/{Topic.CMD}", Command.STOP, qos=1)
        except aiomqtt.MqttError as err:
            raise BatoceraCommandError(f"Could not send stop: {err}", StatusCodes.SERVICE_UNAVAILABLE) from err
        _LOG.info("[%s] Stopping the game", self.log_id)

    def game_cover_url(self, system: str, game_id: str) -> str:
        """Return the link the Remote loads a game's cover from."""
        return cover_server.game_cover_url(self.identifier, system, game_id, self._config.broker_host)

    def system_logo_url(self, system: str) -> str | None:
        """Return the link the Remote loads a system's logo from, or None when there is none."""
        return cover_server.system_logo_url(self.identifier, system, self._config.broker_host)

    async def toggle_pause(self) -> None:
        """Pause or resume the running game, through the helper so its paused status stays right."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        answer = await self._request(RequestOp.PAUSE, paused=not self.status.paused)
        self.status.paused = bool(answer.get("paused", not self.status.paused))
        self.push_update()

    async def launch_game(self, system: str, game_id: str) -> None:
        """
        Launch a game from the catalog, waking the box first if it is off or asleep.

        A woken box takes a while to be ready, so that launch finishes in the
        background and the Remote gets its answer straight away.
        """
        game = self.catalog.game(system, game_id)
        if game is None:
            raise BatoceraCommandError(f"No game {game_id} in {system}", StatusCodes.NOT_FOUND)
        if self.state in (media_player.States.OFF, media_player.States.UNKNOWN):
            await self.power_on()
            self._run_in_background(self._launch_when_ready(system, game_id, game.name))
            return
        await self._request(RequestOp.LAUNCH, system=system, game=game_id)
        _LOG.info("[%s] Launching %s", self.log_id, game.name)

    async def fetch_cover(self, system: str, game_id: str) -> bytes | None:
        """
        Ask the box for a game's cover, for the cover server.

        :return: the JPEG; b"" when the box has none; None when it cannot be asked now
        """
        try:
            answer = await self._request(RequestOp.COVER, system=system, game=game_id)
        except BatoceraCommandError as err:
            if err.status == StatusCodes.NOT_FOUND:
                return b""
            _LOG.debug("[%s] Cover for %s/%s not available now: %s", self.log_id, system, game_id, err)
            return None
        try:
            return base64.b64decode(str(answer.get("jpeg", "")), validate=True)
        except (binascii.Error, ValueError):
            _LOG.warning("[%s] Cover for %s/%s was not valid base64", self.log_id, system, game_id)
            return b""

    async def _launch_when_ready(self, system: str, game_id: str, name: str) -> None:
        """Wait for a woken box to be idle in EmulationStation, then launch."""
        try:
            async with asyncio.timeout(LAUNCH_WAKE_TIMEOUT):
                while self.state != media_player.States.ON:
                    await asyncio.sleep(1)
            await self._request(RequestOp.LAUNCH, system=system, game=game_id)
            _LOG.info("[%s] Launching %s after waking the box", self.log_id, name)
        except TimeoutError:
            _LOG.error("[%s] The box did not wake in time to launch %s", self.log_id, name)
        except BatoceraCommandError as err:
            _LOG.error("[%s] Could not launch %s after waking the box: %s", self.log_id, name, err)

    async def _tick(self) -> None:
        """Refresh the entities once a minute during a game, so playtime keeps counting."""
        while True:
            await asyncio.sleep(TICK_SECONDS)
            if self.in_game:
                self.push_update()

    async def _update_logo(self, system: str, data: bytes) -> None:
        """Turn a system's logo into a tile for the browser, off the event loop."""
        tile = await asyncio.to_thread(render_logo_tile, data) if data else None
        cover_server.set_logo(self.identifier, system, tile)
        if data and tile is None:
            _LOG.info("[%s] The %s logo could not be drawn; the browser shows a folder instead", self.log_id, system)

    def _run_in_background(self, coroutine: Any) -> None:
        """Run a task the Remote does not wait for, keeping a reference until it ends."""
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    async def send_hotkey(self, hotkey: Hotkey) -> None:
        """Send an in-game action, such as pause or save state, over SSH."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        if not self._config.ssh_enabled:
            raise BatoceraCommandError(
                "In-game controls need SSH, which is not set up", StatusCodes.SERVICE_UNAVAILABLE
            )
        await self._run_on_box(hotkey.shell_command)
        _LOG.info("[%s] Sent %s", self.log_id, hotkey)

    async def send_menu_input(self, menu_input: MenuInput) -> None:
        """Press a key in EmulationStation's menus, such as up or OK, over SSH."""
        if self.in_game:
            raise BatoceraCommandError(
                "A game is running: menu keys only work in EmulationStation", StatusCodes.CONFLICT
            )
        if self.state != media_player.States.ON:
            raise BatoceraCommandError("The box is not on", StatusCodes.SERVICE_UNAVAILABLE)
        if not self._config.ssh_enabled:
            raise BatoceraCommandError(
                "Menu navigation needs SSH, which is not set up", StatusCodes.SERVICE_UNAVAILABLE
            )
        await self._run_on_box(menu_input.shell_command)
        _LOG.debug("[%s] Pressed %s", self.log_id, menu_input.name)

    async def _run_on_box(self, command: str) -> str:
        """Run a command on the box over SSH."""
        try:
            return await self._shell.run(self._config, command)
        except BoxShellError as err:
            status = StatusCodes.UNAUTHORIZED if err.login_refused else StatusCodes.SERVICE_UNAVAILABLE
            raise BatoceraCommandError(str(err), status) from err

    async def _request(self, op: RequestOp, **fields: Any) -> dict[str, Any]:
        """
        Send a request to the helper and wait for its answer on resp/<id>.

        :raises BatoceraCommandError: not connected, no answer in time, or refused
        """
        client = self._connection
        if client is None:
            raise BatoceraCommandError("Not connected to the broker", StatusCodes.SERVICE_UNAVAILABLE)

        request_id = secrets.token_hex(8)
        reply: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = reply
        payload = json.dumps({"id": request_id, "op": op, **fields})
        try:
            await client.publish(f"{self._config.base_topic}/{Topic.REQ}", payload, qos=1)
            async with asyncio.timeout(REQUEST_TIMEOUT):
                answer = await reply
        except TimeoutError as err:
            raise BatoceraCommandError(f"The box did not answer {op}", StatusCodes.TIMEOUT) from err
        except aiomqtt.MqttError as err:
            raise BatoceraCommandError(f"Could not send {op}: {err}", StatusCodes.SERVICE_UNAVAILABLE) from err
        finally:
            self._pending.pop(request_id, None)

        if not answer.get("ok"):
            error = str(answer.get("error") or RequestError.FAILED)
            if error == RequestError.LOCKED:
                _LOG.warning("[%s] The box refused %s: Home Assistant's lock is on", self.log_id, op)
            raise BatoceraCommandError(f"The box refused {op}: {error}", _status_for(error))
        return answer

    def _resolve_request(self, request_id: str, text: str) -> None:
        """Hand an answer from resp/<id> to the request waiting for it."""
        reply = self._pending.get(request_id)
        if reply is not None and not reply.done():
            reply.set_result(_json_object(text))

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
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._tick())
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
        """Leave the broker cleanly, and close any SSH connection to the box."""
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        await self._shell.close()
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
        elif subtopic.startswith(f"{Topic.CATALOG_SYSTEM}/"):
            _LOG.debug("[%s] %s: %d bytes", self.log_id, subtopic, len(raw))
            self.catalog.update_system(subtopic.removeprefix(f"{Topic.CATALOG_SYSTEM}/"), bytes(raw))
            return
        elif subtopic.startswith(f"{Topic.CATALOG_LOGO}/"):
            _LOG.debug("[%s] %s: %d bytes", self.log_id, subtopic, len(raw))
            self._run_in_background(self._update_logo(subtopic.removeprefix(f"{Topic.CATALOG_LOGO}/"), bytes(raw)))
            return
        else:
            text = raw.decode(errors="replace")
            _LOG.debug("[%s] %s: %s", self.log_id, subtopic, _shorten(text))
            if subtopic.startswith(f"{Topic.RESP}/"):
                self._resolve_request(subtopic.removeprefix(f"{Topic.RESP}/"), text)
                return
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
            case Topic.PAUSED:
                status.paused = text == Switch.ON
            case Topic.NETWORK:
                status.network = _json_object(text)
            case Topic.LAST_SESSION:
                self.playtime.add_session(_json_object(text))
            case Topic.CATALOG_INDEX:
                self.catalog.update_index(text)
            case _:
                return False
        return True


def _status_for(error: str) -> StatusCodes:
    """Pick the status the Remote is told for an error code from the box."""
    match error:
        case RequestError.LOCKED | RequestError.BUSY | RequestError.SHUTTING_DOWN | RequestError.NOT_PAUSABLE:
            return StatusCodes.CONFLICT
        case RequestError.UNKNOWN_GAME | RequestError.NO_COVER | RequestError.NOT_PLAYING:
            return StatusCodes.NOT_FOUND
        case RequestError.BAD_REQUEST:
            return StatusCodes.BAD_REQUEST
    return StatusCodes.SERVER_ERROR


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
