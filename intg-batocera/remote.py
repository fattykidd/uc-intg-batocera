"""
Remote entity for the Batocera box: every command, ready to use.

Opened straight from the Remote's entity list, with the physical buttons
already mapped and two on-screen pages, so the box can be driven without
building an activity first.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
from typing import Any

import ucapi
from commands import COMMAND_NAMES, Action, named_actions, toggle_power
from const import DeviceConfig
from device import BatoceraDevice
from status import BatoceraCommandError
from ucapi import EntityTypes, media_player, remote
from ucapi.ui import (
    Buttons,
    EntityCommand,
    Size,
    UiItem,
    UiPage,
    create_btn_mapping,
    create_ui_icon,
    create_ui_text,
)
from ucapi_framework import create_entity_id
from ucapi_framework.entities import RemoteEntity

_LOG = logging.getLogger(__name__)

MAX_SEQUENCE = 32
"""Most commands accepted in one send_cmd_sequence."""

MAX_REPEAT = 10
"""Most times one send_cmd or sequence may be repeated."""

MAX_DELAY_MS = 2000
"""Longest pause between commands in a sequence, in milliseconds."""

BUTTON_MAP: list[tuple[Buttons, str, str | None]] = [
    (Buttons.DPAD_UP, "UP", None),
    (Buttons.DPAD_DOWN, "DOWN", None),
    (Buttons.DPAD_LEFT, "LEFT", None),
    (Buttons.DPAD_RIGHT, "RIGHT", None),
    (Buttons.DPAD_MIDDLE, "OK", "QUICK_MENU"),
    (Buttons.BACK, "BACK", None),
    (Buttons.MENU, "MENU", "QUICK_MENU"),
    (Buttons.PLAY, "PAUSE", None),
    (Buttons.STOP, "STOP_GAME", None),
    (Buttons.PREV, "REWIND", None),
    (Buttons.NEXT, "FAST_FORWARD", None),
    (Buttons.RED, "SAVE_STATE", None),
    (Buttons.GREEN, "LOAD_STATE", None),
    (Buttons.YELLOW, "PREVIOUS_SLOT", None),
    (Buttons.BLUE, "NEXT_SLOT", None),
    (Buttons.CHANNEL_UP, "PAGE_UP", None),
    (Buttons.CHANNEL_DOWN, "PAGE_DOWN", None),
    (Buttons.RECORD, "SCREENSHOT", None),
]
"""Physical button, short-press command, long-press command."""

GAME_PAGE: list[tuple[str, str, int, int]] = [
    ("Save state", "SAVE_STATE", 0, 0),
    ("Load state", "LOAD_STATE", 2, 0),
    ("Prev slot", "PREVIOUS_SLOT", 0, 1),
    ("Next slot", "NEXT_SLOT", 2, 1),
    ("Pause", "PAUSE", 0, 2),
    ("Menu", "EMULATOR_MENU", 2, 2),
    ("Rewind", "REWIND", 0, 3),
    ("Fast fwd", "FAST_FORWARD", 2, 3),
    ("Reset", "RESET", 0, 4),
    ("Coin", "INSERT_COIN", 2, 4),
    ("Next disc", "NEXT_DISC", 0, 5),
    ("Bezels", "TOGGLE_BEZELS", 2, 5),
]
"""In-game page: label, command, column, row; each button two columns wide."""

MENUS_PAGE: list[tuple[str, str, int, int, int]] = [
    ("Main menu", "MAIN_MENU", 0, 0, 2),
    ("Quick menu", "QUICK_MENU", 2, 0, 2),
    ("uc:up-arrow-bold", "UP", 1, 1, 2),
    ("uc:left-arrow", "LEFT", 0, 2, 1),
    ("OK", "OK", 1, 2, 2),
    ("uc:right-arrow", "RIGHT", 3, 2, 1),
    ("uc:down-arrow-bold", "DOWN", 1, 3, 2),
    ("Back", "BACK", 0, 4, 2),
    ("Stop game", "STOP_GAME", 2, 4, 2),
    ("Page up", "PAGE_UP", 0, 5, 2),
    ("Page down", "PAGE_DOWN", 2, 5, 2),
]
"""
EmulationStation page: label or icon, command, column, row, width.

Arrows are the Remote's own icons (uc:...), as in Unfolded Circle's example
driver: its font has no arrow characters.
"""


class BatoceraRemote(RemoteEntity):
    """The Batocera box as a ready-mapped remote."""

    def __init__(self, config_device: DeviceConfig, device_instance: BatoceraDevice):
        """Create the entity with its button map and pages, and follow the device."""
        self._device = device_instance
        self._actions: dict[str, Action] = named_actions(device_instance)
        entity_id = create_entity_id(EntityTypes.REMOTE, config_device.identifier)
        _LOG.debug("Initializing remote entity: %s", entity_id)

        super().__init__(
            entity_id,
            f"{config_device.name} Remote",
            [remote.Features.ON_OFF, remote.Features.TOGGLE, remote.Features.SEND_CMD],
            {remote.Attributes.STATE: _remote_state(device_instance.state)},
            simple_commands=COMMAND_NAMES,
            button_mapping=_button_mapping(),
            ui_pages=_ui_pages(),
            cmd_handler=self.handle_command,
        )
        self.subscribe_to_device(device_instance)

    async def sync_state(self) -> None:
        """Push the box's on/off state to the Remote."""
        self.update({remote.Attributes.STATE: _remote_state(self._device.state)})

    async def handle_command(
        self,
        _entity: Any,
        cmd_id: str,
        params: dict[str, Any] | None,
        _: Any | None = None,
    ) -> ucapi.StatusCodes:
        """Carry out power commands and named commands, alone or in a sequence."""
        _LOG.debug("Command %s %s", cmd_id, params or "")
        params = params or {}
        try:
            match cmd_id:
                case remote.Commands.ON:
                    await self._device.power_on()
                case remote.Commands.OFF:
                    await self._device.power_off()
                case remote.Commands.TOGGLE:
                    await toggle_power(self._device)
                case remote.Commands.SEND_CMD:
                    await self._send([params.get("command")], params)
                case remote.Commands.SEND_CMD_SEQUENCE:
                    await self._send(params.get("sequence"), params)
                case _:
                    return ucapi.StatusCodes.NOT_IMPLEMENTED
        except ValueError as err:
            _LOG.warning("Command %s refused: %s", cmd_id, err)
            return ucapi.StatusCodes.BAD_REQUEST
        except BatoceraCommandError as err:
            _LOG.error("Command %s failed: %s", cmd_id, err)
            return err.status
        return ucapi.StatusCodes.OK

    async def _send(self, names: Any, params: dict[str, Any]) -> None:
        """
        Run named commands in order, with the requested repeat and delay.

        Every name is checked before the first one runs, so a bad sequence
        does nothing at all.

        :raises ValueError: an unknown name, or repeat or delay out of range
        """
        if not isinstance(names, list) or not 1 <= len(names) <= MAX_SEQUENCE:
            raise ValueError("expected 1 to 32 commands")
        actions = [self._actions.get(name) for name in names]
        if None in actions:
            raise ValueError(f"unknown command in {names}")
        repeat = _bounded_int(params, "repeat", 1, 1, MAX_REPEAT)
        delay = _bounded_int(params, "delay", 0, 0, MAX_DELAY_MS) / 1000

        steps = [action for _ in range(repeat) for action in actions if action is not None]
        for index, action in enumerate(steps):
            if index and delay:
                await asyncio.sleep(delay)
            await action()


def _remote_state(state: media_player.States) -> remote.States:
    """Turn the media player state into the remote's on/off state."""
    match state:
        case media_player.States.OFF:
            return remote.States.OFF
        case media_player.States.UNKNOWN:
            return remote.States.UNKNOWN
    return remote.States.ON


def _bounded_int(params: dict[str, Any], key: str, default: int, lowest: int, highest: int) -> int:
    """Read a whole number from the command's parameters and check its range."""
    value = params.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not lowest <= value <= highest:
        raise ValueError(f"{key} must be a whole number from {lowest} to {highest}")
    return value


def _button_mapping() -> list:
    """Return the physical button map, power button included."""
    mapping = [create_btn_mapping(Buttons.POWER, EntityCommand(remote.Commands.TOGGLE))]
    for button, short, long in BUTTON_MAP:
        mapping.append(
            create_btn_mapping(
                button,
                remote.create_send_cmd(short),
                remote.create_send_cmd(long) if long else None,
            )
        )
    return mapping


def _ui_pages() -> list[UiPage]:
    """Return the two on-screen pages: in-game controls and EmulationStation menus."""
    game_items = [
        create_ui_text(label, x, y, Size(2, 1), remote.create_send_cmd(command)) for label, command, x, y in GAME_PAGE
    ]
    menu_items = [_page_item(label, command, x, y, width) for label, command, x, y, width in MENUS_PAGE]
    return [
        UiPage("game", "Game", grid=Size(4, 6), items=game_items),
        UiPage("menus", "Menus", grid=Size(4, 6), items=menu_items),
    ]


def _page_item(label: str, command: str, x: int, y: int, width: int) -> UiItem:
    """Return a page button: the Remote's own icon for uc:... names, text otherwise."""
    size = Size(width, 1)
    send = remote.create_send_cmd(command)
    if label.startswith("uc:"):
        return create_ui_icon(label, x, y, size, send)
    return create_ui_text(label, x, y, size, send)
