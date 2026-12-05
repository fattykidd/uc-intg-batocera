"""
Game browser for the Batocera media player.

Built entirely from the catalog the box keeps retained on the broker, so
browsing works even while the box is asleep; only launching wakes it.

Browser ids:
- root: favourites, recently played, then one folder per system
- favourites, recent: games across all systems
- system:<name> and folder:<name>:<path>: a system's sub-folders, then its games
- game:<name>:<game id>: one game, which plays when tapped

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from catalog import Game
from device import BatoceraDevice
from ucapi import StatusCodes, media_player
from ucapi.api_definitions import Pagination
from ucapi.media_player import BrowseMediaItem, BrowseOptions, BrowseResults, MediaClass

ROOT = "root"
FAVOURITES = "favourites"
RECENT = "recent"
SYSTEM_PREFIX = "system:"
FOLDER_PREFIX = "folder:"
GAME_PREFIX = "game:"

RECENT_LIMIT = 50
"""Games listed under Recently played."""

GAME_ICON = "icon://uc:gamepad-modern"
"""Shown for games the box has no cover for."""


def browse(device: BatoceraDevice, options: BrowseOptions) -> BrowseResults | StatusCodes:
    """Answer one browse request from the Remote."""
    media_id = options.media_id or ROOT
    catalog = device.catalog

    if media_id == ROOT:
        title, items = device.name, _root_items(device)
    elif media_id == FAVOURITES:
        title, items = "Favourites", [_game_item(device, game, with_system=True) for game in catalog.favourites()]
    elif media_id == RECENT:
        title = "Recently played"
        items = [_game_item(device, game, with_system=True) for game in catalog.recently_played(RECENT_LIMIT)]
    elif media_id.startswith(SYSTEM_PREFIX):
        system = media_id.removeprefix(SYSTEM_PREFIX)
        title, items = catalog.full_name(system), _folder_items(device, system, "")
    elif media_id.startswith(FOLDER_PREFIX):
        system, _, path = media_id.removeprefix(FOLDER_PREFIX).partition(":")
        title, items = path.rsplit("/", 1)[-1], _folder_items(device, system, path)
    else:
        return StatusCodes.NOT_FOUND

    paging = options.paging
    start, end = paging.offset, paging.offset + paging.limit
    page = items[start:end]
    return BrowseResults(
        media=BrowseMediaItem(
            media_id=media_id,
            title=title[:255],
            media_class=MediaClass.DIRECTORY,
            can_browse=True,
            can_play=False,
            items=page,
        ),
        pagination=Pagination(page=paging.page, limit=paging.limit, count=len(items)),
    )


def game_from_media_id(media_id: str) -> tuple[str, str] | None:
    """Return (system, game id) from a game's browser id, or None if it is not one."""
    if not media_id.startswith(GAME_PREFIX):
        return None
    system, _, game_id = media_id.removeprefix(GAME_PREFIX).partition(":")
    return (system, game_id) if system and game_id else None


def _root_items(device: BatoceraDevice) -> list[BrowseMediaItem]:
    """Return the top level: favourites and recently played when there are any, then systems."""
    catalog = device.catalog
    items = []
    if catalog.favourites():
        items.append(_directory(FAVOURITES, "Favourites"))
    if catalog.recently_played(1):
        items.append(_directory(RECENT, "Recently played"))
    for system in catalog.systems():
        subtitle = f"{system.count} games" if system.count != 1 else "1 game"
        logo = device.system_logo_url(system.name)
        items.append(_directory(f"{SYSTEM_PREFIX}{system.name}", system.full_name, subtitle, logo))
    return items


def _folder_items(device: BatoceraDevice, system: str, path: str) -> list[BrowseMediaItem]:
    """Return one folder of a system: its sub-folders, then its games."""
    subfolders, games = device.catalog.folder(system, path)
    items = [_directory(f"{FOLDER_PREFIX}{system}:{folder}", folder.rsplit("/", 1)[-1]) for folder in subfolders]
    items.extend(_game_item(device, game, with_system=False) for game in games)
    return items


def _directory(media_id: str, title: str, subtitle: str | None = None, thumbnail: str | None = None) -> BrowseMediaItem:
    """Return a folder the Remote can open, with a picture when there is one."""
    return BrowseMediaItem(
        media_id=media_id,
        title=title[:255],
        subtitle=subtitle,
        media_class=MediaClass.DIRECTORY,
        can_browse=True,
        can_play=False,
        thumbnail=thumbnail,
    )


def _game_item(device: BatoceraDevice, game: Game, *, with_system: bool) -> BrowseMediaItem:
    """Return a game the Remote can launch, with its cover when the box has one."""
    details = [device.catalog.full_name(game.system)] if with_system else []
    details += [str(game.year)] if game.year else []
    details += [game.genre] if game.genre and not with_system else []
    return BrowseMediaItem(
        media_id=f"{GAME_PREFIX}{game.system}:{game.id}",
        title=game.name[:255],
        subtitle=" · ".join(details) or None,
        media_class=MediaClass.GAME,
        media_type=media_player.MediaContentType.GAME,
        can_browse=False,
        can_play=True,
        thumbnail=device.game_cover_url(game.system, game.id) if game.has_cover else GAME_ICON,
    )
