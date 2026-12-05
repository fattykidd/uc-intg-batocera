"""
What the driver knows about a box, and the error its commands raise.

Shared by the device and both ways of reaching the box (links), so neither
has to import the other.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from dataclasses import dataclass, field
from typing import Any

from ucapi import StatusCodes


class BatoceraCommandError(Exception):
    """A command could not be carried out; status is what the Remote is told."""

    def __init__(self, message: str, status: StatusCodes) -> None:
        """Keep the status code for the Remote."""
        super().__init__(message)
        self.status = status


@dataclass
class BoxStatus:
    """Everything the box has told us so far, through whichever link."""

    availability: str = ""
    state: str = ""
    game: str = ""
    system: str = ""
    emulator: str = ""
    started_at: str = ""
    game_id: str = ""
    paused: bool = False
    network: dict[str, Any] = field(default_factory=dict)
    """How to wake the box: its network card's mac and the network's broadcast address."""
