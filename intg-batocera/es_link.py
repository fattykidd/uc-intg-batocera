"""
Reaching a Batocera box over SSH alone, through EmulationStation's web API.

For boxes without Home Assistant or vjt's helper. EmulationStation's web
server always answers requests from the box itself, so every call is a curl
to localhost run over SSH: public web access stays off. The running game is
polled every couple of seconds; the catalog, covers and logos are read on
demand. Stopping and shutting down follow what vjt's ha-batocera helper does
(https://github.com/vjt/ha-batocera), with thanks.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import json
import logging
import os
import posixpath
import shlex
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from catalog import Game, System
from const import Availability, BoxState, Hotkey
from covers import cover_server
from link import BoxLink
from status import BatoceraCommandError
from ucapi import StatusCodes

if TYPE_CHECKING:
    from device import BatoceraDevice

_LOG = logging.getLogger(__name__)

ES_URL = "http://localhost:1234"
"""EmulationStation's web server, as seen from the box itself."""

POLL_SECONDS = 2.0
"""How often the running game is checked."""

CATALOG_REFRESH_SECONDS = 15 * 60
"""How often the game lists are read again, besides after each game."""

MISSED_POLLS_ALLOWED = 3
"""Failed polls in a row before the box counts as gone (asleep, off or rebooting)."""

STOP_COMMAND = (
    "batocera-es-swissknife --emukill >/dev/null 2>&1; "
    'for service in /etc/init.d/S*hotkeygen; do [ -x "$service" ] && "$service" restart >/dev/null 2>&1; done; '
    "true"
)
"""
Quit the game the way the hotkey does (saves written), forcing it only if it hangs.

Restarting hotkeygen afterwards is vjt's fix: emukill quits through hotkeygen,
which can leave the exit keys held, and the next game would close at once. Its
start-up script's number differs between Batocera versions, so it is found by
name; a box without one still stops the game, and the command still succeeds.
"""

COVER_MEDIA = ("boxart", "thumbnail", "image")
"""
Which of a game's scraped pictures to show, best first: the box art (in its own
field on newer Batocera, otherwise usually the thumbnail), then the main image,
which many scrapers fill with a screenshot or title screen.
"""

SHUTDOWN_SCRIPT = (
    "touch /tmp/shutdown.please; "
    f"curl -s -m 10 {ES_URL}/quit >/dev/null; "
    "i=0; while pidof emulationstation >/dev/null && [ $i -lt 60 ]; do sleep 1; i=$((i+1)); done; "
    "sync; shutdown -P -h now"
)
"""
What EmulationStation's own SHUTDOWN SYSTEM does: quit (saving the game lists),
with the flag that stops it being started again, then power off. As in vjt's
helper, EmulationStation gets up to a minute to save.
"""

NETWORK_COMMAND = (
    "iface=$(ip route show default | awk '{print $5; exit}'); "
    'cat "/sys/class/net/$iface/address"; '
    'ip -4 -o addr show dev "$iface" | awk \'{for (i = 1; i < NF; i++) if ($i == "brd") print $(i + 1)}\''
)
"""Prints the default network card's MAC address, then its network's broadcast address."""


class EsLink(BoxLink):
    """The box as EmulationStation describes it, read over SSH."""

    def __init__(self, device: "BatoceraDevice") -> None:
        """Start unconnected, remembering how to wake the box from last time."""
        super().__init__(device)
        self._network_file = Path(os.getenv("UC_CONFIG_HOME", ".")) / "network" / f"{device.identifier}.json"
        self._catalog_due = 0.0
        self._logos_loaded: set[str] = set()
        self._going_down = asyncio.Event()
        device.status.network = self._load_network()

    # =========================================================================
    # Connection
    # =========================================================================

    async def open(self) -> "EsLink":
        """Check EmulationStation answers; the box is on from here."""
        await self._es_text("/caps")
        status = self.device.status
        status.availability = Availability.ONLINE
        status.state = BoxState.IDLE
        self._going_down.clear()
        self._catalog_due = 0.0
        await self._read_network()
        _LOG.info("[%s] Reached EmulationStation on %s over SSH", self.device.log_id, self.device.config.box_host)
        self.device.push_update()
        return self

    async def run(self) -> None:
        """Poll the running game, and refresh the catalog when due, until the box stops answering or goes down."""
        missed = 0
        while not self._going_down.is_set():
            try:
                running = _json(await self._es_text("/runningGame", quiet=True))
                missed = 0
            except BatoceraCommandError as err:
                missed += 1
                if missed >= MISSED_POLLS_ALLOWED:
                    raise ConnectionError(f"EmulationStation stopped answering: {err}") from err
                await self._wait_for_next_poll()
                continue

            self._apply_running(running if isinstance(running, dict) and "msg" not in running else None)
            if time.monotonic() >= self._catalog_due:
                self._catalog_due = time.monotonic() + CATALOG_REFRESH_SECONDS
                self.device.run_in_background(self._refresh_catalog())
            await self._wait_for_next_poll()
        _LOG.info("[%s] Box is going down; waiting for it to come back", self.device.log_id)

    def going_down(self) -> None:
        """Stop polling a box that was just told to sleep or shut down, and show it as off now."""
        self._going_down.set()
        super().going_down()

    async def _wait_for_next_poll(self) -> None:
        """Wait until the next poll is due, waking early if the box is told to go down."""
        try:
            await asyncio.wait_for(self._going_down.wait(), POLL_SECONDS)
        except TimeoutError:
            pass

    async def close(self) -> None:
        """
        Count the box as off until it answers again.

        A game still showing as running ends here, so time the box spends
        asleep or off is not counted as playtime.
        """
        status = self.device.status
        if status.game_id:
            self._end_session(refresh=False)
            self._clear_game()
        status.availability = Availability.OFFLINE
        status.state = BoxState.OFF
        self.device.push_update()

    # =========================================================================
    # Commands
    # =========================================================================

    async def shutdown(self) -> None:
        """Quit any game, let EmulationStation save and quit, then power off."""
        script = f"{STOP_COMMAND}; {SHUTDOWN_SCRIPT}" if self.device.in_game else SHUTDOWN_SCRIPT
        await self.device.run_on_box(f"nohup sh -c {shlex.quote(script)} >/dev/null 2>&1 &")

    async def launch(self, game: Game) -> None:
        """Ask EmulationStation to launch a game by its path."""
        if not game.path:
            raise BatoceraCommandError(f"No path known for {game.name}", StatusCodes.NOT_FOUND)
        url = shlex.quote(f"{ES_URL}/launch")
        await self.device.run_on_box(f"curl -s -f -m 10 -X POST --data-binary {shlex.quote(game.path)} {url}")

    async def stop(self) -> None:
        """Quit the running game cleanly."""
        await self.device.run_on_box(STOP_COMMAND)

    async def toggle_pause(self) -> None:
        """Pause or resume with the pause hotkey; EmulationStation cannot tell whether it is paused."""
        await self.device.run_on_box(Hotkey.PAUSE.shell_command)
        self.device.status.paused = not self.device.status.paused

    async def fetch_cover(self, system: str, game_id: str) -> bytes | None:
        """Read a game's box art from EmulationStation, or its main image when it has none."""
        urls = [shlex.quote(f"{ES_URL}/systems/{system}/games/{game_id}/media/{media}") for media in COVER_MEDIA]
        command = " || ".join(f"curl -s -f -m 10 {url}" for url in urls) + " || true"
        try:
            return await self.device.run_on_box_bytes(command)
        except BatoceraCommandError as err:
            _LOG.debug("[%s] Cover for %s/%s not available now: %s", self.device.log_id, system, game_id, err)
            return None

    # =========================================================================
    # Running game
    # =========================================================================

    def _apply_running(self, running: dict[str, Any] | None) -> None:
        """Turn one look at /runningGame into the device's status."""
        device, status = self.device, self.device.status
        game_id = str(running.get("id", "")) if running else ""
        if game_id == status.game_id and (running is None) == (status.state != BoxState.PLAYING):
            return

        if status.game_id and game_id != status.game_id:
            self._end_session()
        if running and game_id:
            status.state = BoxState.PLAYING
            status.game = str(running.get("name", ""))
            status.system = str(running.get("systemName", ""))
            status.game_id = game_id
            status.started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            status.paused = False
            device.run_in_background(self._load_now_playing_cover(status.system, game_id))
            _LOG.info("[%s] Playing %s (%s)", device.log_id, status.game, status.system)
        else:
            status.state = BoxState.IDLE
            self._clear_game()
        device.push_update()

    def _clear_game(self) -> None:
        """Forget the game that was running."""
        status = self.device.status
        status.game = status.system = status.game_id = status.started_at = ""
        status.paused = False
        cover_server.set_now_playing(self.device.identifier, b"")

    def _end_session(self, refresh: bool = True) -> None:
        """Count the game that just ended towards today's playtime, and refresh its system's games."""
        status = self.device.status
        if not status.started_at:
            return
        started = datetime.fromisoformat(status.started_at)
        ended = datetime.now(timezone.utc)
        self.device.playtime.add_session(
            {
                "started_at": status.started_at,
                "ended_at": ended.isoformat(timespec="seconds"),
                "seconds": int((ended - started).total_seconds()),
            }
        )
        if refresh:
            self.device.run_in_background(self._refresh_system(status.system))

    async def _load_now_playing_cover(self, system: str, game_id: str) -> None:
        """Show the running game's cover, if it is still the one running."""
        image = await self.fetch_cover(system, game_id)
        if image and self.device.status.game_id == game_id:
            cover_server.set_now_playing(self.device.identifier, image)
            self.device.push_update()

    # =========================================================================
    # Catalog
    # =========================================================================

    async def _refresh_catalog(self) -> None:
        """Read the systems and every system's games, and draw any logos not drawn yet."""
        try:
            entries = _json(await self._es_text("/systems"))
        except BatoceraCommandError as err:
            _LOG.warning("[%s] Could not read the systems: %s", self.device.log_id, err)
            return
        systems = [system for entry in entries if (system := _system_from_es(entry)) is not None]
        self.device.catalog.set_systems(systems)
        for system in systems:
            await self._refresh_system(system.name)
            if system.name not in self._logos_loaded:
                self._logos_loaded.add(system.name)
                await self._load_logo(system.name)
        _LOG.info("[%s] Read %d systems from EmulationStation", self.device.log_id, len(systems))

    async def _refresh_system(self, system: str) -> None:
        """Read one system's games."""
        try:
            rows = _json(await self._es_text(f"/systems/{system}/games"))
        except BatoceraCommandError as err:
            _LOG.warning("[%s] Could not read the %s games: %s", self.device.log_id, system, err)
            return
        rows = [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []
        root = _rom_root(system, [str(row.get("path", "")) for row in rows])
        games = [game for row in rows if (game := _game_from_es(system, row, root)) is not None]
        self.device.catalog.set_games(system, games)

    async def _load_logo(self, system: str) -> None:
        """Read a system's logo and have the device draw it."""
        try:
            data = await self._es_bytes(f"/systems/{system}/logo")
        except BatoceraCommandError:
            return
        if data:
            await self.device.update_logo(system, data)

    # =========================================================================
    # Network, for Wake-on-LAN
    # =========================================================================

    async def _read_network(self) -> None:
        """Read how to wake the box, and remember it for when the box is asleep."""
        try:
            lines = (await self.device.run_on_box(NETWORK_COMMAND)).split()
        except BatoceraCommandError as err:
            _LOG.warning("[%s] Could not read the box's network card: %s", self.device.log_id, err)
            return
        if len(lines) >= 2 and len(lines[0]) == 17:
            network = {"mac": lines[0], "broadcast": lines[1]}
            if network != self.device.status.network:
                self.device.status.network = network
                self._save_network(network)

    def _load_network(self) -> dict[str, Any]:
        """Return how to wake the box, as saved last time."""
        try:
            saved = json.loads(self._network_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return saved if isinstance(saved, dict) else {}

    def _save_network(self, network: dict[str, Any]) -> None:
        """Save how to wake the box."""
        try:
            self._network_file.parent.mkdir(parents=True, exist_ok=True)
            self._network_file.write_text(json.dumps(network), encoding="utf-8")
        except OSError as err:
            _LOG.warning("[%s] Could not save the box's network card: %s", self.device.log_id, err)

    # =========================================================================
    # Talking to EmulationStation
    # =========================================================================

    async def _es_text(self, path: str, *, quiet: bool = False) -> str:
        """GET a path from EmulationStation on the box, as text; quiet leaves routine polls out of the log."""
        return await self.device.run_on_box(f"curl -s -f -m 10 {shlex.quote(ES_URL + path)}", quiet=quiet)

    async def _es_bytes(self, path: str) -> bytes:
        """GET a path from EmulationStation on the box, as bytes; b"" when it has nothing there."""
        return await self.device.run_on_box_bytes(f"curl -s -f -m 10 {shlex.quote(ES_URL + path)} || true")


def _json(text: str) -> Any:
    """Parse JSON, or return None."""
    try:
        return json.loads(text) if text else None
    except ValueError:
        return None


def _system_from_es(entry: Any) -> System | None:
    """Turn one /systems entry into a System, keeping only real, visible game systems with games."""
    if not isinstance(entry, dict) or not entry.get("name"):
        return None
    if entry.get("gamesystem") != "true" or entry.get("collection") == "true" or entry.get("groupsystem") == "true":
        return None
    if entry.get("visible") == "false":
        return None
    count = entry.get("visibleGames")
    if not isinstance(count, int) or count <= 0:
        return None
    name = str(entry["name"])
    return System(name=name, full_name=str(entry.get("fullname") or name), count=count, hash="")


def _game_from_es(system: str, row: dict[str, Any], root: str) -> Game | None:
    """Turn one /systems/<name>/games entry into a Game; hidden games are left out."""
    game_id, name, path = str(row.get("id", "")), str(row.get("name", "")), str(row.get("path", ""))
    if not game_id or not name or not path or row.get("hidden") == "true":
        return None
    folder = posixpath.relpath(posixpath.dirname(path), root) if root else ""
    released = str(row.get("releasedate", ""))
    return Game(
        id=game_id,
        name=name,
        system=system,
        year=int(released[:4]) if released[:4].isdigit() else None,
        genre=str(row.get("genre", "")),
        folder="" if folder == "." else folder,
        favourite=row.get("favorite") == "true",
        has_cover=any(media in row for media in COVER_MEDIA),
        last_played=str(row.get("lastplayed", "")),
        path=path,
    )


def _rom_root(system: str, paths: list[str]) -> str:
    """Return the folder a system's ROMs live in, so sub-folders can be shown as in EmulationStation."""
    folders = [posixpath.dirname(path) for path in paths if path.startswith("/")]
    if not folders:
        return ""
    standard = f"/userdata/roms/{system}"
    if all(folder == standard or folder.startswith(standard + "/") for folder in folders):
        return standard
    try:
        return posixpath.commonpath(folders)
    except ValueError:
        return ""
