"""
Commands run on the Batocera box over SSH.

Used for what the MQTT helper cannot do, such as sleep. Each command opens its
own short connection, so nothing is left open while the box sleeps.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging

import asyncssh
from const import SSH_TIMEOUT, DeviceConfig

_LOG = logging.getLogger(__name__)


class BoxShellError(Exception):
    """An SSH command on the box failed."""

    def __init__(self, message: str, *, login_refused: bool = False) -> None:
        """Keep whether the failure was the login itself."""
        super().__init__(message)
        self.login_refused = login_refused


async def run_on_box(config: DeviceConfig, command: str) -> str:
    """
    Run one command on the box and return what it printed.

    The box's host key is not checked: Batocera creates a new one on every
    reinstall, and the connection only ever goes to an address on your own
    network that you typed in during setup.

    :raises BoxShellError: the box cannot be reached, refuses the login, or
        the command fails
    """
    try:
        async with asyncio.timeout(SSH_TIMEOUT):
            async with asyncssh.connect(
                config.box_host,
                username=config.ssh_username,
                password=config.ssh_password,
                known_hosts=None,
            ) as connection:
                result = await connection.run(command, check=True)
    except asyncssh.PermissionDenied as err:
        raise BoxShellError(f"Box {config.box_host} refused the SSH login", login_refused=True) from err
    except asyncssh.ProcessError as err:
        raise BoxShellError(f"Command failed on the box (exit {err.exit_status}): {command}") from err
    except (OSError, asyncssh.Error, TimeoutError) as err:
        raise BoxShellError(f"Could not reach box {config.box_host} over SSH: {err}") from err

    _LOG.debug("Ran on %s: %s", config.box_host, command)
    return str(result.stdout or "")
