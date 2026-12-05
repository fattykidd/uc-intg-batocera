"""
Commands run on the Batocera box over SSH.

Used for what the MQTT helper cannot do: sleep, and the in-game hotkeys. The
connection is opened on first use and kept, so a button press costs one
command rather than a whole login. A connection that went stale, such as
after the box slept, is noticed and reopened once.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging

import asyncssh
from const import SSH_KEEPALIVE, SSH_TIMEOUT, DeviceConfig

_LOG = logging.getLogger(__name__)


class BoxShellError(Exception):
    """An SSH command on the box failed."""

    def __init__(self, message: str, *, login_refused: bool = False) -> None:
        """Keep whether the failure was the login itself."""
        super().__init__(message)
        self.login_refused = login_refused


class BoxShell:
    """One kept-open SSH connection to a box, shared by every command."""

    def __init__(self) -> None:
        """Nothing is opened until the first command."""
        self._connection: asyncssh.SSHClientConnection | None = None
        self._login: tuple[str, str, str] | None = None
        self._lock = asyncio.Lock()

    async def run(self, config: DeviceConfig, command: str, *, quiet: bool = False) -> str:
        """
        Run one command on the box and return what it printed, as text.

        Takes the config on every call, so a changed address or password from
        a new setup is picked up: the old connection is closed and a new one
        opened with the new login.

        Routine commands repeated every few seconds pass quiet=True, so the log
        shows only what happens; their failures are still reported.

        :raises BoxShellError: the box cannot be reached, refuses the login, or
            the command fails
        """
        return str(await self._run(config, command, text=True, quiet=quiet))

    async def run_bytes(self, config: DeviceConfig, command: str) -> bytes:
        """Run one command on the box and return what it printed, as bytes (for images)."""
        output = await self._run(config, command, text=False, quiet=False)
        return output if isinstance(output, bytes) else output.encode()

    async def _run(self, config: DeviceConfig, command: str, text: bool, quiet: bool) -> bytes | str:
        """Run a command, reconnecting once if the kept connection went stale."""
        login = (config.box_host, config.ssh_username, config.ssh_password)
        async with self._lock:
            if login != self._login:
                await self._close_connection()
                self._login = login
            for attempt in (1, 2):
                try:
                    return await self._run_once(config, command, text, quiet)
                except (asyncssh.PermissionDenied, asyncssh.ProcessError) as err:
                    raise _error(config, command, err) from err
                except (OSError, asyncssh.Error, TimeoutError) as err:
                    await self._close_connection()
                    if attempt == 2:
                        raise _error(config, command, err) from err
                    _LOG.debug("SSH connection to %s went stale (%s), reconnecting", config.box_host, err)
        raise BoxShellError(f"Could not run on the box: {command}")

    async def close(self) -> None:
        """Close the connection, if one is open."""
        async with self._lock:
            await self._close_connection()

    async def _run_once(self, config: DeviceConfig, command: str, text: bool, quiet: bool) -> bytes | str:
        """Run a command on the current connection, opening one if needed."""
        async with asyncio.timeout(SSH_TIMEOUT):
            if self._connection is None:
                self._connection = await asyncssh.connect(
                    config.box_host,
                    username=config.ssh_username,
                    password=config.ssh_password,
                    known_hosts=None,
                    keepalive_interval=SSH_KEEPALIVE,
                )
            result = await self._connection.run(command, check=True, encoding="utf-8" if text else None)
        if not quiet:
            _LOG.debug("Ran on %s: %s", config.box_host, command)
        output = result.stdout
        if text:
            return str(output or "")
        return bytes(output) if isinstance(output, (bytes, bytearray)) else b""

    async def _close_connection(self) -> None:
        """Close the connection without taking the lock."""
        if self._connection is not None:
            connection, self._connection = self._connection, None
            connection.close()
            try:
                async with asyncio.timeout(SSH_TIMEOUT):
                    await connection.wait_closed()
            except (OSError, asyncssh.Error, TimeoutError):
                pass


def _error(config: DeviceConfig, command: str, err: Exception) -> BoxShellError:
    """Turn an SSH failure into a BoxShellError that says what went wrong."""
    if isinstance(err, asyncssh.PermissionDenied):
        return BoxShellError(f"Box {config.box_host} refused the SSH login", login_refused=True)
    if isinstance(err, asyncssh.ProcessError):
        return BoxShellError(f"Command failed on the box (exit {err.exit_status}): {command}")
    return BoxShellError(f"Could not reach box {config.box_host} over SSH: {err}")
