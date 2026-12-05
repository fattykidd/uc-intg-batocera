"""
Batocera integration driver for the Unfolded Circle Remote.

Entry point: sets up logging, the driver, its saved configuration and the
setup flow, then serves the Integration API until stopped.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
import os

from const import DeviceConfig
from covers import cover_server
from device import BatoceraDevice
from media_player import BatoceraMediaPlayer
from remote import BatoceraRemote
from sensor import create_sensors
from setup import BatoceraSetupFlow
from ucapi_framework import BaseConfigManager, BaseIntegrationDriver, get_config_path

LOGGERS = (
    "driver",
    "device",
    "media_player",
    "remote",
    "setup",
    "covers",
    "shell",
    "catalog",
    "logos",
    "sensor",
    "playtime",
)


async def main() -> None:
    """Start the integration driver."""
    logging.basicConfig()
    level = os.getenv("UC_LOG_LEVEL", "DEBUG").upper()
    for name in LOGGERS:
        logging.getLogger(name).setLevel(level)

    driver = BaseIntegrationDriver(
        device_class=BatoceraDevice,
        entity_classes=[BatoceraMediaPlayer, BatoceraRemote, create_sensors],  # type: ignore[arg-type]
    )

    driver.config_manager = BaseConfigManager(
        get_config_path(driver.api.config_dir_path),
        driver.on_device_added,
        driver.on_device_removed,
        config_class=DeviceConfig,
    )
    await driver.register_all_device_instances()

    await cover_server.start()

    setup_handler = BatoceraSetupFlow.create_handler(driver)
    await driver.api.init("driver.json", setup_handler)

    await asyncio.Future()


if __name__ == "__main__":
    asyncio.run(main())
