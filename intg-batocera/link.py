"""
The common shape of the two ways the driver reaches a Batocera box.

- MqttLink (mqtt_link.py): through vjt's ha-batocera helper and an MQTT broker.
- EsLink (es_link.py): over SSH alone, asking EmulationStation's web API on the box.

The device owns everything the entities see (status, catalog, playtime) and
hands a link only the job of filling it in and carrying out box commands.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any

from const import Availability

if TYPE_CHECKING:
    from catalog import Game
    from device import BatoceraDevice


class BoxLink(ABC):
    """One way of reaching a box, driven by the device's connection loop."""

    def __init__(self, device: "BatoceraDevice") -> None:
        """Keep the device whose status this link fills in."""
        self.device = device

    @abstractmethod
    async def open(self) -> Any:
        """
        Connect; return anything that is not None on success.

        :raises Exception: the box or broker cannot be reached; the device retries with backoff
        """

    @abstractmethod
    async def run(self) -> None:
        """Keep the device's status up to date until the connection is lost."""

    @abstractmethod
    async def close(self) -> None:
        """Leave cleanly."""

    @abstractmethod
    async def shutdown(self) -> None:
        """Shut the box down, letting EmulationStation save its game lists first."""

    @abstractmethod
    async def launch(self, game: "Game") -> None:
        """Launch a game from the catalog."""

    @abstractmethod
    async def stop(self) -> None:
        """Quit the running game cleanly."""

    @abstractmethod
    async def toggle_pause(self) -> None:
        """Pause or resume the running game, updating the device's paused status."""

    def going_down(self) -> None:
        """Show the box as off straight away, as it was just told to sleep or shut down."""
        self.device.status.availability = Availability.OFFLINE
        self.device.push_update()

    @abstractmethod
    async def fetch_cover(self, system: str, game_id: str) -> bytes | None:
        """
        Get a game's cover for the cover server.

        :return: the image; b"" when the box has none; None when it cannot be asked now
        """
