"""
The box's game catalog, as published by the ha-batocera helper.

catalog/index lists the systems; catalog/system/<name> holds each system's
games as gzip-compressed JSON rows (see docs/internals.md in vjt's
ha-batocera). This module keeps both in memory and answers the questions the
game browser asks: favourites, recently played, a system's folders and games.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import gzip
import json
import logging
from dataclasses import dataclass
from typing import Any

_LOG = logging.getLogger(__name__)

FLAG_FAVOURITE = 1
FLAG_HAS_COVER = 2


@dataclass(frozen=True)
class System:
    """One system from catalog/index."""

    name: str
    full_name: str
    count: int
    hash: str


@dataclass(frozen=True)
class Game:
    """One game row from catalog/system/<name>."""

    id: str
    name: str
    system: str
    year: int | None
    genre: str
    folder: str
    favourite: bool
    has_cover: bool
    last_played: str
    """EmulationStation's local time, such as 20261102T183000; empty if never."""
    path: str = ""
    """The ROM's path on the box; only known through EmulationStation's web API."""


class Catalog:
    """Systems and games of one box, kept up to date from its retained topics."""

    def __init__(self) -> None:
        """Start empty; the retained topics fill it as soon as the driver subscribes."""
        self._systems: dict[str, System] = {}
        self._games: dict[str, list[Game]] = {}

    # =========================================================================
    # Updates from the box
    # =========================================================================

    def update_index(self, text: str) -> None:
        """Replace the list of systems from catalog/index, dropping systems that went away."""
        try:
            entries = json.loads(text) if text else []
        except ValueError:
            _LOG.warning("catalog/index is not valid JSON, keeping the old one")
            return
        systems = []
        for entry in entries if isinstance(entries, list) else []:
            if isinstance(entry, dict) and entry.get("name"):
                name = str(entry["name"])
                systems.append(
                    System(
                        name=name,
                        full_name=str(entry.get("fullname") or name),
                        count=_int(entry.get("count")),
                        hash=str(entry.get("hash", "")),
                    )
                )
        self.set_systems(systems)

    def set_systems(self, systems: list[System]) -> None:
        """Replace the list of systems, dropping the games of systems that went away."""
        self._systems = {system.name: system for system in systems}
        for gone in set(self._games) - set(self._systems):
            del self._games[gone]

    def set_games(self, system: str, games: list[Game]) -> None:
        """Replace one system's games."""
        self._games[system] = sorted(games, key=lambda game: game.name.casefold())

    def update_system(self, name: str, payload: bytes) -> None:
        """Replace one system's games from catalog/system/<name>; empty clears it."""
        if not payload:
            self._games.pop(name, None)
            return
        try:
            rows = json.loads(gzip.decompress(payload))
        except (OSError, EOFError, ValueError):
            _LOG.warning("catalog/system/%s could not be read, keeping the old one", name)
            return
        self.set_games(name, [game for row in rows if (game := _game_from_row(name, row)) is not None])

    # =========================================================================
    # Questions from the browser
    # =========================================================================

    def systems(self) -> list[System]:
        """Return the systems that have games, by full name."""
        return sorted(
            (system for system in self._systems.values() if self._games.get(system.name)),
            key=lambda system: system.full_name.casefold(),
        )

    def full_name(self, system: str) -> str:
        """Return a system's full name, or its short name if unknown."""
        found = self._systems.get(system)
        return found.full_name if found else system

    def game(self, system: str, game_id: str) -> Game | None:
        """Return one game, or None if the catalog does not have it."""
        return next((game for game in self._games.get(system, []) if game.id == game_id), None)

    def favourites(self) -> list[Game]:
        """Return every favourite, across all systems, by name."""
        return sorted((game for game in self._all_games() if game.favourite), key=lambda game: game.name.casefold())

    def recently_played(self, limit: int) -> list[Game]:
        """Return the most recently played games, newest first."""
        played = [game for game in self._all_games() if game.last_played]
        return sorted(played, key=lambda game: game.last_played, reverse=True)[:limit]

    def folder(self, system: str, path: str = "") -> tuple[list[str], list[Game]]:
        """
        Return what one folder of a system holds: its sub-folders, then its games.

        :param path: the folder under the system, such as Fighter or a/b; empty for the top
        :return: the sub-folders' full paths, by name, and the games directly in it
        """
        prefix = f"{path}/" if path else ""
        subfolders: set[str] = set()
        games = []
        for game in self._games.get(system, []):
            if game.folder == path:
                games.append(game)
            elif game.folder.startswith(prefix):
                child = game.folder.removeprefix(prefix).split("/", 1)[0]
                subfolders.add(prefix + child)
        return sorted(subfolders, key=str.casefold), games

    def _all_games(self) -> list[Game]:
        """Return every game of every system."""
        return [game for games in self._games.values() for game in games]


def _game_from_row(system: str, row: Any) -> Game | None:
    """Turn one catalog row into a Game, or None if the row is not usable."""
    if not isinstance(row, list) or len(row) < 9 or not row[0] or not row[1]:
        return None
    flags = _int(row[5])
    year = row[2] if isinstance(row[2], int) else None
    return Game(
        id=str(row[0]),
        name=str(row[1]),
        system=system,
        year=year,
        genre=str(row[3] or ""),
        folder=str(row[8] or ""),
        favourite=bool(flags & FLAG_FAVOURITE),
        has_cover=bool(flags & FLAG_HAS_COVER),
        last_played=str(row[7] or ""),
    )


def _int(value: Any) -> int:
    """Return a whole number, or 0 for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) else 0
