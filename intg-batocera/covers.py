"""
Cover art server for the Batocera integration.

The Remote only shows pictures it can download from a link, but the box sends
covers as image data over MQTT. This small web server hands them out:

- /cover/<box id>/now.jpg: the now-playing cover, kept in memory as the box
  publishes it.
- /cover/<box id>/<system>/<game id>.jpg: a game's cover for the browser. The
  first request asks the box for it; after that it is served from a cache on
  disk, so each cover crosses the network once.
- /logo/<box id>/<system>.png: a system's logo as a square tile, made from
  the logo the box publishes (see logos.py).

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import hashlib
import logging
import os
import re
import socket
from collections.abc import Awaitable, Callable
from pathlib import Path

from aiohttp import web
from const import DEFAULT_COVER_HTTP_PORT

_LOG = logging.getLogger(__name__)

CACHE_SECONDS = 86400
"""How long the Remote may keep a cover it downloaded."""

MAX_PARALLEL_FETCHES = 4
"""Covers asked of the box at once; a browser page asks for many together."""

_SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
"""Box ids, system names and game ids that are safe to use as file names."""

CoverFetcher = Callable[[str, str], Awaitable[bytes | None]]
"""
Asks a box for a game's cover: (system, game id) -> JPEG bytes.

Returns b"" when the box has no cover for the game, and None when it could
not be asked right now (the box is asleep, say), so it is asked again later.
"""


class CoverServer:
    """Serves now-playing and browser covers for every box."""

    def __init__(self) -> None:
        """Read the settings; the server starts with start()."""
        self._port = int(os.getenv("COVER_HTTP_PORT", str(DEFAULT_COVER_HTTP_PORT)))
        self._host_override = os.getenv("COVER_HTTP_HOST", "").strip()
        self._cache_dir = Path(os.getenv("UC_CONFIG_HOME", ".")) / "covers"
        self._now_playing: dict[str, bytes] = {}
        self._logos: dict[tuple[str, str], bytes] = {}
        self._fetchers: dict[str, CoverFetcher] = {}
        self._no_cover: set[tuple[str, str, str]] = set()
        self._in_flight: dict[tuple[str, str, str], asyncio.Task[bytes | None]] = {}
        self._fetch_slots = asyncio.Semaphore(MAX_PARALLEL_FETCHES)
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        """Start listening on all interfaces."""
        app = web.Application()
        app.router.add_get("/cover/{box_id}/now.jpg", self._handle_now_playing)
        app.router.add_get("/cover/{box_id}/{system}/{game_id}.jpg", self._handle_game)
        app.router.add_get("/logo/{box_id}/{system}.png", self._handle_logo)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self._port).start()
        _LOG.info("Cover server listening on port %d, caching in %s", self._port, self._cache_dir)

    async def stop(self) -> None:
        """Stop the server."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    # =========================================================================
    # Boxes
    # =========================================================================

    def register_box(self, box_id: str, fetcher: CoverFetcher) -> None:
        """Tell the server how to ask a box for its game covers."""
        self._fetchers[box_id] = fetcher

    def set_now_playing(self, box_id: str, image: bytes) -> None:
        """Store a box's now-playing cover; empty data clears it."""
        if image:
            self._now_playing[box_id] = image
        else:
            self._now_playing.pop(box_id, None)

    def set_logo(self, box_id: str, system: str, tile: bytes | None) -> None:
        """Store a system's logo tile; None clears it."""
        if tile:
            self._logos[(box_id, system)] = tile
        else:
            self._logos.pop((box_id, system), None)

    # =========================================================================
    # Links for the Remote
    # =========================================================================

    def now_playing_url(self, box_id: str, reachable_via: str) -> str:
        """
        Return the link to a box's now-playing cover, or "" when there is none.

        The link ends in a short fingerprint of the picture, so the Remote
        downloads a new cover instead of showing the one it saved earlier.

        :param reachable_via: an address on the Remote's network (the broker's),
            used to work out which of this server's addresses to put in the link
        """
        image = self._now_playing.get(box_id)
        if not image:
            return ""
        fingerprint = hashlib.sha1(image, usedforsecurity=False).hexdigest()[:12]
        return f"{self._base_url(reachable_via)}/cover/{box_id}/now.jpg?v={fingerprint}"

    def game_cover_url(self, box_id: str, system: str, game_id: str, reachable_via: str) -> str:
        """Return the link to a game's cover for the browser."""
        return f"{self._base_url(reachable_via)}/cover/{box_id}/{system}/{game_id}.jpg"

    def system_logo_url(self, box_id: str, system: str, reachable_via: str) -> str | None:
        """Return the link to a system's logo tile, or None when there is none."""
        tile = self._logos.get((box_id, system))
        if not tile:
            return None
        fingerprint = hashlib.sha1(tile, usedforsecurity=False).hexdigest()[:12]
        return f"{self._base_url(reachable_via)}/logo/{box_id}/{system}.png?v={fingerprint}"

    def _base_url(self, reachable_via: str) -> str:
        """Return http://<this server>:<port>, with the address the Remote can reach."""
        host = self._host_override or _local_address_towards(reachable_via)
        return f"http://{host}:{self._port}"

    # =========================================================================
    # Requests from the Remote
    # =========================================================================

    async def _handle_now_playing(self, request: web.Request) -> web.Response:
        """Serve one box's now-playing cover."""
        image = self._now_playing.get(request.match_info["box_id"])
        if not image:
            raise web.HTTPNotFound()
        return _jpeg(image)

    async def _handle_game(self, request: web.Request) -> web.Response:
        """Serve a game's cover from the cache, asking the box for it the first time."""
        key = (request.match_info["box_id"], request.match_info["system"], request.match_info["game_id"])
        if not all(_SAFE_NAME.match(part) for part in key) or key[0] not in self._fetchers:
            raise web.HTTPNotFound()
        if key in self._no_cover:
            raise web.HTTPNotFound()

        path = self._cache_dir.joinpath(*key[:2], f"{key[2]}.jpg")
        if path.is_file():
            return _jpeg(await asyncio.to_thread(path.read_bytes))

        image = await self._fetch_once(key, path)
        if image is None:
            raise web.HTTPServiceUnavailable()
        if not image:
            self._no_cover.add(key)
            raise web.HTTPNotFound()
        return _jpeg(image)

    async def _handle_logo(self, request: web.Request) -> web.Response:
        """Serve a system's logo tile."""
        tile = self._logos.get((request.match_info["box_id"], request.match_info["system"]))
        if not tile:
            raise web.HTTPNotFound()
        return web.Response(
            body=tile,
            content_type="image/png",
            headers={"Cache-Control": f"public, max-age={CACHE_SECONDS}"},
        )

    async def _fetch_once(self, key: tuple[str, str, str], path: Path) -> bytes | None:
        """Ask the box for a cover, sharing one request (and one cache write) between requests at once."""
        task = self._in_flight.get(key)
        if task is None:
            task = asyncio.create_task(self._fetch(key, path))
            self._in_flight[key] = task
            task.add_done_callback(lambda _: self._in_flight.pop(key, None))
        return await asyncio.shield(task)

    async def _fetch(self, key: tuple[str, str, str], path: Path) -> bytes | None:
        """Ask the box for a cover, a few at a time, and keep it on disk."""
        box_id, system, game_id = key
        async with self._fetch_slots:
            image = await self._fetchers[box_id](system, game_id)
        if image:
            await asyncio.to_thread(_write_file, path, image)
        return image


def _jpeg(image: bytes) -> web.Response:
    """Return a cover the Remote may cache: JPEG, or PNG when the box gave a PNG."""
    return web.Response(
        body=image,
        content_type="image/png" if image.startswith(b"\x89PNG") else "image/jpeg",
        headers={"Cache-Control": f"public, max-age={CACHE_SECONDS}"},
    )


def _write_file(path: Path, data: bytes) -> None:
    """Write a file whole, so a half-written cover is never served."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_suffix(".part")
    partial.write_bytes(data)
    partial.replace(path)


def _local_address_towards(address: str) -> str:
    """
    Return this machine's own IP address on the route to another address.

    Nothing is sent: connecting a UDP socket only asks the system which of its
    addresses it would use, which is the one the Remote can reach as well.
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect((address, 9))
            return probe.getsockname()[0]
    except OSError as err:
        _LOG.warning("Could not work out this server's address towards %s: %s", address, err)
        return socket.gethostname()


cover_server = CoverServer()
"""The one cover server the driver runs; every box shares it."""
