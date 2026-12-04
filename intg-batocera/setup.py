"""
Setup flow for the Batocera integration.

Asks how the box is reached, then checks it before saving:

- Through ha-batocera and MQTT: that the broker accepts the login, that the
  helper has published the box's availability there, and, when SSH is filled
  in, that the box accepts the SSH login.
- Over SSH alone: that the box accepts the SSH login and that EmulationStation
  answers on it.

:license: Mozilla Public License Version 2.0, see LICENSE for more details.
"""

import asyncio
import logging
from typing import Any

import aiomqtt
from const import (
    DEFAULT_DEVICE_NAME,
    DEFAULT_MQTT_PORT,
    DEFAULT_SSH_USERNAME,
    DEFAULT_TOPIC_PREFIX,
    Connection,
    DeviceConfig,
    PowerOffMode,
    Topic,
)
from shell import BoxShell, BoxShellError
from ucapi import IntegrationSetupError, RequestUserInput, SetupError
from ucapi_framework import BaseSetupFlow

_LOG = logging.getLogger(__name__)

PROBE_TIMEOUT = 5.0
"""Seconds allowed to connect to the broker, and then to receive availability."""

_AUTH_REASON_CODES = frozenset({4, 5, 134, 135})
"""MQTT connect codes meaning a bad user name or password, or not authorised."""


ES_CHECK_COMMAND = "curl -s -f -m 10 http://localhost:1234/caps"
"""Answers when EmulationStation's web server is up on the box."""


class BatoceraSetupFlow(BaseSetupFlow[DeviceConfig]):
    """Manual setup: how the box is reached, and the logins that go with it."""

    def get_manual_entry_form(self) -> RequestUserInput:
        """Return the setup form."""
        return RequestUserInput(
            {"en": "Batocera setup"},
            [
                {
                    "id": "connection",
                    "label": {"en": "Connect through"},
                    "field": {
                        "dropdown": {
                            "value": Connection.MQTT,
                            "items": [
                                {"id": Connection.MQTT, "label": {"en": "ha-batocera and MQTT"}},
                                {"id": Connection.ES, "label": {"en": "SSH only (no Home Assistant)"}},
                            ],
                        }
                    },
                },
                {
                    "id": "info",
                    "label": {"en": "Broker and box"},
                    "field": {
                        "label": {
                            "value": {
                                "en": (
                                    "With ha-batocera: the MQTT broker it uses, a login for this "
                                    "integration, and the box's device name (device= in "
                                    "ha-batocera.conf). With SSH only: leave the broker empty, and "
                                    "fill in the box's address and SSH login below."
                                )
                            }
                        }
                    },
                },
                {
                    "id": "name",
                    "label": {"en": "Name on the Remote"},
                    "field": {"text": {"value": "Batocera"}},
                },
                {
                    "id": "broker_host",
                    "label": {"en": "Broker address"},
                    "field": {"text": {"value": ""}},
                },
                {
                    "id": "broker_port",
                    "label": {"en": "Broker port"},
                    "field": {"number": {"value": DEFAULT_MQTT_PORT, "min": 1, "max": 65535}},
                },
                {
                    "id": "broker_username",
                    "label": {"en": "Broker user name"},
                    "field": {"text": {"value": ""}},
                },
                {
                    "id": "broker_password",
                    "label": {"en": "Broker password"},
                    "field": {"password": {"value": ""}},
                },
                {
                    "id": "device_name",
                    "label": {"en": "Box device name"},
                    "field": {"text": {"value": DEFAULT_DEVICE_NAME}},
                },
                {
                    "id": "topic_prefix",
                    "label": {"en": "Topic prefix (leave as is unless changed on the box)"},
                    "field": {"text": {"value": DEFAULT_TOPIC_PREFIX}},
                },
                {
                    "id": "ssh_info",
                    "label": {"en": "SSH (optional)"},
                    "field": {
                        "label": {
                            "value": {
                                "en": (
                                    "Needed for SSH only. With ha-batocera, optional: it adds sleep, "
                                    "the in-game controls and menu navigation."
                                )
                            }
                        }
                    },
                },
                {
                    "id": "box_host",
                    "label": {"en": "Box address"},
                    "field": {"text": {"value": ""}},
                },
                {
                    "id": "ssh_username",
                    "label": {"en": "SSH user name"},
                    "field": {"text": {"value": DEFAULT_SSH_USERNAME}},
                },
                {
                    "id": "ssh_password",
                    "label": {"en": "SSH password (Batocera's default is linux)"},
                    "field": {"password": {"value": ""}},
                },
                {
                    "id": "power_off_mode",
                    "label": {"en": "Power button turns the box"},
                    "field": {
                        "dropdown": {
                            "value": PowerOffMode.SHUTDOWN,
                            "items": [
                                {"id": PowerOffMode.SHUTDOWN, "label": {"en": "Off (shut down)"}},
                                {"id": PowerOffMode.SLEEP, "label": {"en": "To sleep (needs SSH)"}},
                            ],
                        }
                    },
                },
            ],
        )

    async def query_device(self, input_values: dict[str, Any]) -> DeviceConfig | SetupError | RequestUserInput:
        """Check the entered details and return the config to save."""
        config = _config_from_input(input_values)
        if config is None:
            return self.get_manual_entry_form()

        if config.connection == Connection.MQTT:
            try:
                availability = await _read_availability(config)
            except (aiomqtt.MqttError, TimeoutError) as err:
                return _setup_error(config, err)
            _LOG.info("Found box %s, currently %s", config.base_topic, availability)

        if config.ssh_enabled:
            check = ES_CHECK_COMMAND if config.connection == Connection.ES else "true"
            if (error := await _check_ssh(config, check)) is not None:
                return error
        elif config.power_off_mode == PowerOffMode.SLEEP:
            _LOG.warning("Sleep needs SSH, which was left empty: the power button will shut down instead")
            config.power_off_mode = PowerOffMode.SHUTDOWN

        return config


async def _check_ssh(config: DeviceConfig, command: str) -> SetupError | None:
    """Run a command over SSH; return the setup error to show, or None when it worked."""
    shell = BoxShell()
    try:
        await shell.run(config, command)
    except BoxShellError as err:
        _LOG.error("%s", err)
        if err.login_refused:
            return SetupError(IntegrationSetupError.AUTHORIZATION_ERROR)
        if command == ES_CHECK_COMMAND and "Command failed" in str(err):
            _LOG.error("SSH works, but EmulationStation does not answer on %s", config.box_host)
            return SetupError(IntegrationSetupError.NOT_FOUND)
        return SetupError(IntegrationSetupError.CONNECTION_REFUSED)
    finally:
        await shell.close()
    _LOG.info("SSH login to %s works", config.box_host)
    return None


def _config_from_input(input_values: dict[str, Any]) -> DeviceConfig | None:
    """Build the config from the form, or return None when something required is missing."""
    try:
        broker_port = int(input_values.get("broker_port", DEFAULT_MQTT_PORT))
    except (TypeError, ValueError):
        _LOG.warning("Broker port is not a number, showing the form again")
        return None

    connection = Connection.ES if _text(input_values, "connection") == Connection.ES else Connection.MQTT
    broker_host = _text(input_values, "broker_host")
    box_host = _text(input_values, "box_host")
    ssh_password = str(input_values.get("ssh_password", ""))
    if connection == Connection.MQTT and not broker_host:
        _LOG.warning("Broker address is required with ha-batocera, showing the form again")
        return None
    if connection == Connection.ES and not (box_host and ssh_password):
        _LOG.warning("Box address and SSH password are required with SSH only, showing the form again")
        return None

    device_name = _text(input_values, "device_name") or DEFAULT_DEVICE_NAME
    topic_prefix = _text(input_values, "topic_prefix") or DEFAULT_TOPIC_PREFIX
    power_off_mode = _text(input_values, "power_off_mode")
    identifier = f"es_{device_name}" if connection == Connection.ES else f"{topic_prefix}_{device_name}"
    return DeviceConfig(
        identifier=identifier,
        name=_text(input_values, "name") or "Batocera",
        broker_host=broker_host,
        broker_port=broker_port,
        broker_username=_text(input_values, "broker_username"),
        broker_password=str(input_values.get("broker_password", "")),
        device_name=device_name,
        topic_prefix=topic_prefix,
        box_host=box_host,
        ssh_username=_text(input_values, "ssh_username") or DEFAULT_SSH_USERNAME,
        ssh_password=ssh_password,
        power_off_mode=PowerOffMode.SLEEP if power_off_mode == PowerOffMode.SLEEP else PowerOffMode.SHUTDOWN,
        connection=connection,
    )


def _setup_error(config: DeviceConfig, err: Exception) -> SetupError:
    """Log why the broker check failed and return the matching setup error."""
    if isinstance(err, TimeoutError):
        _LOG.error(
            "Nothing on %s/%s: is ha-batocera installed, and is the device name right?",
            config.base_topic,
            Topic.AVAILABILITY,
        )
        return SetupError(IntegrationSetupError.NOT_FOUND)

    if isinstance(err, aiomqtt.MqttCodeError) and _is_auth_error(err.rc):
        _LOG.error("Broker %s refused the login: %s", config.broker_host, err)
        return SetupError(IntegrationSetupError.AUTHORIZATION_ERROR)

    _LOG.error("Could not connect to broker %s:%s: %s", config.broker_host, config.broker_port, err)
    return SetupError(IntegrationSetupError.CONNECTION_REFUSED)


async def _read_availability(config: DeviceConfig) -> str:
    """
    Connect to the broker and return the box's retained availability.

    :raises aiomqtt.MqttError: the broker cannot be reached or refuses the login
    :raises TimeoutError: the helper has never published to this topic
    """
    topic = f"{config.base_topic}/{Topic.AVAILABILITY}"
    async with aiomqtt.Client(
        hostname=config.broker_host,
        port=config.broker_port,
        username=config.broker_username or None,
        password=config.broker_password or None,
        timeout=PROBE_TIMEOUT,
    ) as client:
        await client.subscribe(topic, qos=1)
        async with asyncio.timeout(PROBE_TIMEOUT):
            async for message in client.messages:
                return _payload_text(message.payload)
    raise TimeoutError(topic)


def _text(input_values: dict[str, Any], key: str) -> str:
    """Return a form value as trimmed text."""
    return str(input_values.get(key, "")).strip()


def _payload_text(payload: Any) -> str:
    """Decode an MQTT payload to text."""
    if isinstance(payload, (bytes, bytearray)):
        return payload.decode(errors="replace")
    return "" if payload is None else str(payload)


def _is_auth_error(code: Any) -> bool:
    """Tell whether an MQTT connect code means the login was rejected."""
    value = getattr(code, "value", code)
    return value in _AUTH_REASON_CODES
