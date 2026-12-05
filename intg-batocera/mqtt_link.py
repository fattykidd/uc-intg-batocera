"""
Reaching a Batocera box through vjt's ha-batocera helper and an MQTT broker.

The helper publishes the box's state, catalog, covers and logos as retained
topics and answers requests on req / resp/<id> (see docs/internals.md in
https://github.com/vjt/ha-batocera). This link listens to all of it and turns
it into the device's status; the driver never talks to the box directly.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import base64
import binascii
import json
import logging
import secrets
from contextlib import AsyncExitStack
from typing import TYPE_CHECKING, Any

import aiomqtt
from const import REQUEST_TIMEOUT, Command, RequestError, RequestOp, Switch, Topic
from covers import cover_server
from link import BoxLink
from status import BatoceraCommandError
from ucapi import StatusCodes

if TYPE_CHECKING:
    from catalog import Game

_LOG = logging.getLogger(__name__)

KEEPALIVE = 30
"""Seconds between MQTT pings, so a dead broker is noticed within a minute."""


class MqttLink(BoxLink):
    """The box as published by its ha-batocera helper on the broker."""

    def __init__(self, device: Any) -> None:
        """Start unconnected."""
        super().__init__(device)
        self._client: aiomqtt.Client | None = None
        self._exit_stack: AsyncExitStack | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    # =========================================================================
    # Connection
    # =========================================================================

    async def open(self) -> aiomqtt.Client:
        """Connect to the broker and subscribe to everything the box publishes."""
        config = self.device.config
        stack = AsyncExitStack()
        client = await stack.enter_async_context(
            aiomqtt.Client(
                hostname=config.broker_host,
                port=config.broker_port,
                username=config.broker_username or None,
                password=config.broker_password or None,
                identifier=f"uc-intg-batocera-{config.identifier}",
                keepalive=KEEPALIVE,
            )
        )
        self._exit_stack, self._client = stack, client
        await client.subscribe(f"{config.base_topic}/#", qos=1)
        _LOG.info(
            "[%s] Listening on %s/# at %s:%s",
            self.device.log_id,
            config.base_topic,
            config.broker_host,
            config.broker_port,
        )
        return client

    async def run(self) -> None:
        """Handle messages until the broker connection drops."""
        if self._client is None:
            return
        async for message in self._client.messages:
            self._handle_message(str(message.topic), message.payload)

    async def close(self) -> None:
        """Leave the broker cleanly."""
        self._client = None
        if self._exit_stack is not None:
            stack, self._exit_stack = self._exit_stack, None
            try:
                await stack.aclose()
            except aiomqtt.MqttError as err:
                _LOG.debug("[%s] Broker was already gone: %s", self.device.log_id, err)

    # =========================================================================
    # Commands
    # =========================================================================

    async def shutdown(self) -> None:
        """Shut down through the helper, which has EmulationStation save its game lists first."""
        await self._request(RequestOp.SHUTDOWN)

    async def launch(self, game: "Game") -> None:
        """Launch a game through the helper."""
        await self._request(RequestOp.LAUNCH, system=game.system, game=game.id)

    async def stop(self) -> None:
        """Quit the running game through the helper, so saves are written."""
        if self._client is None:
            raise BatoceraCommandError("Not connected to the broker", StatusCodes.SERVICE_UNAVAILABLE)
        try:
            await self._client.publish(f"{self.device.config.base_topic}/{Topic.CMD}", Command.STOP, qos=1)
        except aiomqtt.MqttError as err:
            raise BatoceraCommandError(f"Could not send stop: {err}", StatusCodes.SERVICE_UNAVAILABLE) from err

    async def toggle_pause(self) -> None:
        """Pause or resume through the helper, so its paused status stays right."""
        status = self.device.status
        answer = await self._request(RequestOp.PAUSE, paused=not status.paused)
        status.paused = bool(answer.get("paused", not status.paused))

    async def fetch_cover(self, system: str, game_id: str) -> bytes | None:
        """Ask the helper for a game's cover."""
        try:
            answer = await self._request(RequestOp.COVER, system=system, game=game_id)
        except BatoceraCommandError as err:
            if err.status == StatusCodes.NOT_FOUND:
                return b""
            _LOG.debug("[%s] Cover for %s/%s not available now: %s", self.device.log_id, system, game_id, err)
            return None
        try:
            return base64.b64decode(str(answer.get("jpeg", "")), validate=True)
        except (binascii.Error, ValueError):
            _LOG.warning("[%s] Cover for %s/%s was not valid base64", self.device.log_id, system, game_id)
            return b""

    async def _request(self, op: RequestOp, **fields: Any) -> dict[str, Any]:
        """
        Send a request to the helper and wait for its answer on resp/<id>.

        :raises BatoceraCommandError: not connected, no answer in time, or refused
        """
        client = self._client
        if client is None:
            raise BatoceraCommandError("Not connected to the broker", StatusCodes.SERVICE_UNAVAILABLE)

        request_id = secrets.token_hex(8)
        reply: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[request_id] = reply
        payload = json.dumps({"id": request_id, "op": op, **fields})
        try:
            await client.publish(f"{self.device.config.base_topic}/{Topic.REQ}", payload, qos=1)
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
                _LOG.warning("[%s] The box refused %s: Home Assistant's lock is on", self.device.log_id, op)
            raise BatoceraCommandError(f"The box refused {op}: {error}", _status_for(error))
        return answer

    # =========================================================================
    # Messages from the box
    # =========================================================================

    def _handle_message(self, topic: str, payload: Any) -> None:
        """Store one message from the helper and tell the entities."""
        device = self.device
        prefix = f"{device.config.base_topic}/"
        if not topic.startswith(prefix):
            return
        subtopic = topic.removeprefix(prefix)
        raw = bytes(payload) if isinstance(payload, (bytes, bytearray)) else b""

        if subtopic == Topic.COVER:
            _LOG.debug("[%s] cover: %d bytes", device.log_id, len(raw))
            cover_server.set_now_playing(device.identifier, raw)
        elif subtopic.startswith(f"{Topic.CATALOG_SYSTEM}/"):
            _LOG.debug("[%s] %s: %d bytes", device.log_id, subtopic, len(raw))
            device.catalog.update_system(subtopic.removeprefix(f"{Topic.CATALOG_SYSTEM}/"), raw)
            return
        elif subtopic.startswith(f"{Topic.CATALOG_LOGO}/"):
            _LOG.debug("[%s] %s: %d bytes", device.log_id, subtopic, len(raw))
            device.run_in_background(device.update_logo(subtopic.removeprefix(f"{Topic.CATALOG_LOGO}/"), raw))
            return
        else:
            text = raw.decode(errors="replace")
            _LOG.debug("[%s] %s: %s", device.log_id, subtopic, _shorten(text))
            if subtopic.startswith(f"{Topic.RESP}/"):
                self._resolve_request(subtopic.removeprefix(f"{Topic.RESP}/"), text)
                return
            if not self._apply_text(subtopic, text):
                return

        device.push_update()

    def _apply_text(self, subtopic: str, text: str) -> bool:
        """Apply a text message; return True when entity state may have changed."""
        device = self.device
        status = device.status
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
                device.playtime.add_session(_json_object(text))
            case Topic.CATALOG_INDEX:
                device.catalog.update_index(text)
            case _:
                return False
        return True

    def _resolve_request(self, request_id: str, text: str) -> None:
        """Hand an answer from resp/<id> to the request waiting for it."""
        reply = self._pending.get(request_id)
        if reply is not None and not reply.done():
            reply.set_result(_json_object(text))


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
