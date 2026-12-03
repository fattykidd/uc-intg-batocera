"""
Cover art server for the Batocera integration.

The Remote only shows pictures it can download from a link, but the box sends
its covers as raw image data over MQTT. This small web server keeps the latest
covers in memory and serves them, so the driver can hand the Remote a link.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import hashlib
import logging
import os
import socket

from aiohttp import web
from const import DEFAULT_COVER_HTTP_PORT

_LOG = logging.getLogger(__name__)

CACHE_SECONDS = 86400
"""How long the Remote may keep a cover; each new cover gets a new link anyway."""


class CoverServer:
    """Serves each box's now-playing cover at /cover/<box id>/now.jpg."""

    def __init__(self) -> None:
        """Read the port and host settings; the server starts with start()."""
        self._port = int(os.getenv("COVER_HTTP_PORT", str(DEFAULT_COVER_HTTP_PORT)))
        self._host_override = os.getenv("COVER_HTTP_HOST", "").strip()
        self._now_playing: dict[str, bytes] = {}
        self._runner: web.AppRunner | None = None

    async def start(self) -> None:
        """Start listening on all interfaces."""
        app = web.Application()
        app.router.add_get("/cover/{box_id}/now.jpg", self._handle_now_playing)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        await web.TCPSite(self._runner, "0.0.0.0", self._port).start()
        _LOG.info("Cover server listening on port %d", self._port)

    async def stop(self) -> None:
        """Stop the server."""
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None

    def set_now_playing(self, box_id: str, image: bytes) -> None:
        """Store a box's now-playing cover; empty data clears it."""
        if image:
            self._now_playing[box_id] = image
        else:
            self._now_playing.pop(box_id, None)

    def now_playing_url(self, box_id: str, reachable_via: str) -> str:
        """
        Return the link to a box's now-playing cover, or "" when there is none.

        The link ends in a short fingerprint of the picture, so the Remote
        downloads a new cover instead of showing the one it saved earlier.

        :param box_id: the box's identifier
        :param reachable_via: an address on the Remote's network (the broker's),
            used to work out which of this server's addresses to put in the link
        """
        image = self._now_playing.get(box_id)
        if not image:
            return ""
        fingerprint = hashlib.sha1(image, usedforsecurity=False).hexdigest()[:12]
        host = self._host_override or _local_address_towards(reachable_via)
        return f"http://{host}:{self._port}/cover/{box_id}/now.jpg?v={fingerprint}"

    async def _handle_now_playing(self, request: web.Request) -> web.Response:
        """Serve one box's now-playing cover."""
        image = self._now_playing.get(request.match_info["box_id"])
        if not image:
            raise web.HTTPNotFound()
        return web.Response(
            body=image,
            content_type="image/jpeg",
            headers={"Cache-Control": f"public, max-age={CACHE_SECONDS}"},
        )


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
