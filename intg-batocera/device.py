"""
One Batocera box, whichever way the driver reaches it.

The device holds what the entities show (status, catalog, playtime) and the
commands they send. Reaching the box is the link's job: through vjt's
ha-batocera helper over MQTT (mqtt_link.py), or over SSH alone through
EmulationStation's web API (es_link.py). SSH is shared by both, for sleep,
the in-game hotkeys and menu navigation.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
from asyncio import AbstractEventLoop
from typing import Any

from catalog import Catalog
from const import (
    LAUNCH_WAKE_TIMEOUT,
    SLEEP_COMMAND,
    Availability,
    BoxState,
    Connection,
    DeviceConfig,
    Hotkey,
    MenuInput,
    PowerOffMode,
)
from covers import cover_server
from es_link import EsLink
from link import BoxLink
from logos import render_logo_tile
from mqtt_link import MqttLink
from playtime import PlaytimeLog
from shell import BoxShell, BoxShellError
from status import BatoceraCommandError, BoxStatus
from ucapi import StatusCodes, media_player
from ucapi_framework import BaseConfigManager, PersistentConnectionDevice
from ucapi_framework.helpers import MediaPlayerAttributes
from wol import send_magic_packet

_LOG = logging.getLogger(__name__)

BACKOFF_MAX = {Connection.MQTT: 60.0, Connection.ES: 10.0}
"""
Longest wait, in seconds, between reconnection attempts.

Shorter over SSH: there an unanswered attempt means the box is asleep or off,
and a woken box should show as on within seconds.
"""

TICK_SECONDS = 60
"""How often entities are refreshed during a game, so playtime keeps counting."""

__all__ = ["BatoceraCommandError", "BatoceraDevice"]


class BatoceraDevice(PersistentConnectionDevice):
    """One Batocera box, followed through its link."""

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
            backoff_max=BACKOFF_MAX.get(device_config.connection, BACKOFF_MAX[Connection.MQTT]),
            config_manager=config_manager,
            driver=driver,
        )
        self._config: DeviceConfig = device_config
        self._shell = BoxShell()
        self._background: set[asyncio.Task[None]] = set()
        self._ticker: asyncio.Task[None] | None = None
        self.status = BoxStatus()
        self.catalog = Catalog()
        self.playtime = PlaytimeLog(self.identifier)
        self._link: BoxLink = EsLink(self) if device_config.connection == Connection.ES else MqttLink(self)
        cover_server.register_box(self.identifier, self.fetch_cover)

    # =========================================================================
    # Identity
    # =========================================================================

    @property
    def config(self) -> DeviceConfig:
        """Return the box's saved setup."""
        return self._config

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
        """Return the address the driver talks to: the broker, or the box itself over SSH."""
        return self._config.peer_host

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
            MEDIA_IMAGE_URL=cover_server.now_playing_url(self.identifier, self._config.peer_host) if playing else "",
        )

    def game_cover_url(self, system: str, game_id: str) -> str:
        """Return the link the Remote loads a game's cover from."""
        return cover_server.game_cover_url(self.identifier, system, game_id, self._config.peer_host)

    def system_logo_url(self, system: str) -> str | None:
        """Return the link the Remote loads a system's logo from, or None when there is none."""
        return cover_server.system_logo_url(self.identifier, system, self._config.peer_host)

    # =========================================================================
    # Commands
    # =========================================================================

    async def power_on(self) -> None:
        """Wake the box with a Wake-on-LAN packet to its network card."""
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
        """Put the box to sleep over SSH, or shut it down cleanly."""
        if self._config.power_off_mode == PowerOffMode.SLEEP:
            if self._config.ssh_enabled:
                await self.run_on_box(SLEEP_COMMAND)
                await self._shell.close()
                self._link.going_down()
                _LOG.info("[%s] Box is going to sleep", self.log_id)
                return
            _LOG.warning("[%s] Sleep needs SSH, which is not set up: shutting down instead", self.log_id)
        await self._link.shutdown()
        self._link.going_down()
        _LOG.info("[%s] Box is shutting down", self.log_id)

    async def stop_game(self) -> None:
        """Quit the running game cleanly."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        await self._link.stop()
        _LOG.info("[%s] Stopping the game", self.log_id)

    async def toggle_pause(self) -> None:
        """Pause or resume the running game."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        await self._link.toggle_pause()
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
            self.run_in_background(self._launch_when_ready(system, game_id))
            return
        await self._link.launch(game)
        _LOG.info("[%s] Launching %s", self.log_id, game.name)

    async def fetch_cover(self, system: str, game_id: str) -> bytes | None:
        """Get a game's cover for the cover server, through the link."""
        return await self._link.fetch_cover(system, game_id)

    async def send_hotkey(self, hotkey: Hotkey) -> None:
        """Send an in-game action, such as save state, over SSH."""
        if not self.in_game:
            raise BatoceraCommandError("No game is running", StatusCodes.CONFLICT)
        if not self._config.ssh_enabled:
            raise BatoceraCommandError(
                "In-game controls need SSH, which is not set up", StatusCodes.SERVICE_UNAVAILABLE
            )
        await self.run_on_box(hotkey.shell_command)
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
        await self.run_on_box(menu_input.shell_command)
        _LOG.debug("[%s] Pressed %s", self.log_id, menu_input.name)

    # =========================================================================
    # Shared with the links
    # =========================================================================

    async def run_on_box(self, command: str, *, quiet: bool = False) -> str:
        """Run a command on the box over SSH and return its text output; quiet leaves it out of the log."""
        try:
            return await self._shell.run(self._config, command, quiet=quiet)
        except BoxShellError as err:
            raise _command_error(err) from err

    async def run_on_box_bytes(self, command: str) -> bytes:
        """Run a command on the box over SSH and return its output as bytes."""
        try:
            return await self._shell.run_bytes(self._config, command)
        except BoxShellError as err:
            raise _command_error(err) from err

    async def update_logo(self, system: str, data: bytes) -> None:
        """Turn a system's logo into a tile for the browser, off the event loop."""
        tile = await asyncio.to_thread(render_logo_tile, data) if data else None
        cover_server.set_logo(self.identifier, system, tile)
        if data and tile is None:
            _LOG.info("[%s] The %s logo could not be drawn; the browser shows a folder instead", self.log_id, system)

    def run_in_background(self, coroutine: Any) -> None:
        """Run a task the Remote does not wait for, keeping a reference until it ends."""
        task = asyncio.create_task(coroutine)
        self._background.add(task)
        task.add_done_callback(self._background.discard)

    # =========================================================================
    # Connection
    # =========================================================================

    async def establish_connection(self) -> Any:
        """Connect through the link, and start the once-a-minute refresh."""
        connection = await self._link.open()
        if self._ticker is None or self._ticker.done():
            self._ticker = asyncio.create_task(self._tick())
        return connection

    async def maintain_connection(self) -> None:
        """Follow the box until the link loses it."""
        await self._link.run()

    async def close_connection(self) -> None:
        """Close the link and any SSH connection to the box."""
        if self._ticker is not None:
            self._ticker.cancel()
            self._ticker = None
        await self._shell.close()
        await self._link.close()

    # =========================================================================
    # Background work
    # =========================================================================

    async def _launch_when_ready(self, system: str, game_id: str) -> None:
        """Wait for a woken box to be idle in EmulationStation, then launch."""
        game = self.catalog.game(system, game_id)
        if game is None:
            return
        try:
            async with asyncio.timeout(LAUNCH_WAKE_TIMEOUT):
                while self.state != media_player.States.ON:
                    await asyncio.sleep(1)
            await self._link.launch(game)
            _LOG.info("[%s] Launching %s after waking the box", self.log_id, game.name)
        except TimeoutError:
            _LOG.error("[%s] The box did not wake in time to launch %s", self.log_id, game.name)
        except BatoceraCommandError as err:
            _LOG.error("[%s] Could not launch %s after waking the box: %s", self.log_id, game.name, err)

    async def _tick(self) -> None:
        """Refresh the entities once a minute during a game, so playtime keeps counting."""
        while True:
            await asyncio.sleep(TICK_SECONDS)
            if self.in_game:
                self.push_update()


def _command_error(err: BoxShellError) -> BatoceraCommandError:
    """Turn an SSH failure into the error the Remote is told about."""
    status = StatusCodes.UNAUTHORIZED if err.login_refused else StatusCodes.SERVICE_UNAVAILABLE
    return BatoceraCommandError(str(err), status)
