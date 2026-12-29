"""Config flow for Schlage Sense BLE.

Setup pairs the lock locally: pick the lock, enter its Programming Code, then
put the lock in pairing mode while Home Assistant listens. The keys and the
Programming Code are stored only in the config entry.
"""

from __future__ import annotations

import asyncio
import logging
import re
import uuid
from typing import Any

import voluptuous as vol
from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import callback
from homeassistant.helpers.selector import (
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .commissioning import (
    CommissionError,
    CommissionResult,
    allegion_addresses,
    async_commission,
)
from .const import (
    AUTH_MODE_PAIRING,
    CONF_AUTH_MODE,
    CONF_CAT,
    CONF_CODE_LENGTH,
    CONF_NAME,
    CONF_POLL_INTERVAL,
    CONF_PROGRAMMING_CODE,
    CONF_SAT,
    CONF_USER_ID,
    DEFAULT_CODE_LENGTH,
    DEFAULT_NAME,
    DEFAULT_PAIR_TIMEOUT,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_CODE_LENGTH,
    MAX_TIMEOUT,
    MIN_CODE_LENGTH,
    MIN_TIMEOUT,
)

_LOGGER = logging.getLogger(__name__)

CONF_TIMEOUT = "timeout"

PASSWORD = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))

_MAC_RE = re.compile(r"^([0-9A-F]{2}:){5}[0-9A-F]{2}$")


def _valid_programming_code(value: Any) -> bool:
    return (
        isinstance(value, str) and re.fullmatch("[0-9]{6}", value.strip()) is not None
    )


class SchlageBleConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Schlage Sense BLE."""

    VERSION = 1

    def __init__(self) -> None:
        self._address: str | None = None
        self._details: dict[str, Any] = {}
        self._pair_task: asyncio.Task[CommissionResult] | None = None
        self._result: CommissionResult | None = None
        self._error: str | None = None

    async def async_step_bluetooth(
        self, discovery_info: BluetoothServiceInfoBleak
    ) -> ConfigFlowResult:
        """Handle a lock discovered by Home Assistant's Bluetooth stack."""
        await self.async_set_unique_id(discovery_info.address.upper())
        self._abort_if_unique_id_configured()
        self._address = discovery_info.address.upper()
        self.context["title_placeholders"] = {
            "name": discovery_info.name or DEFAULT_NAME
        }
        return await self.async_step_pair()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Let the user pick a discovered lock or type its address."""
        errors: dict[str, str] = {}
        if user_input is not None:
            address = str(user_input[CONF_ADDRESS]).strip().upper()
            if not _MAC_RE.match(address):
                errors[CONF_ADDRESS] = "invalid_address"
            else:
                await self.async_set_unique_id(address)
                self._abort_if_unique_id_configured()
                self._address = address
                return await self.async_step_pair()

        configured = self._async_current_ids()
        options = [
            SelectOptionDict(value=addr, label=f"{name or DEFAULT_NAME} ({addr})")
            for addr, name in sorted(allegion_addresses(self.hass).items())
            if addr not in configured
        ]
        schema = vol.Schema(
            {
                vol.Required(CONF_ADDRESS): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect the name and Programming Code, then start listening."""
        errors: dict[str, str] = {}
        if user_input is not None:
            code = str(user_input[CONF_PROGRAMMING_CODE]).strip()
            if not _valid_programming_code(code):
                errors[CONF_PROGRAMMING_CODE] = "invalid_programming_code"
            else:
                self._details = {
                    CONF_NAME: (user_input.get(CONF_NAME) or "").strip()
                    or DEFAULT_NAME,
                    CONF_PROGRAMMING_CODE: code,
                    CONF_POLL_INTERVAL: int(
                        user_input.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
                    ),
                    CONF_CODE_LENGTH: int(
                        user_input.get(CONF_CODE_LENGTH, DEFAULT_CODE_LENGTH)
                    ),
                    CONF_TIMEOUT: int(
                        user_input.get(CONF_TIMEOUT, DEFAULT_PAIR_TIMEOUT)
                    ),
                }
                return await self.async_step_pairing()

        schema = vol.Schema(
            {
                vol.Required(CONF_NAME, default=DEFAULT_NAME): str,
                vol.Required(CONF_PROGRAMMING_CODE): PASSWORD,
                vol.Optional(CONF_TIMEOUT, default=DEFAULT_PAIR_TIMEOUT): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_TIMEOUT, max=MAX_TIMEOUT)
                ),
                vol.Optional(
                    CONF_POLL_INTERVAL, default=DEFAULT_POLL_INTERVAL
                ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
                vol.Optional(CONF_CODE_LENGTH, default=DEFAULT_CODE_LENGTH): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_CODE_LENGTH, max=MAX_CODE_LENGTH)
                ),
            }
        )
        return self.async_show_form(
            step_id="pair",
            data_schema=schema,
            errors=errors,
            description_placeholders={"address": self._address or ""},
        )

    async def _async_pair(self) -> CommissionResult:
        assert self._address is not None
        return await async_commission(
            self.hass,
            self._address,
            self._details[CONF_PROGRAMMING_CODE],
            self._details[CONF_TIMEOUT],
            name=self._details[CONF_NAME],
        )

    async def async_step_pairing(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Listen for the pairing window in the background."""
        if self._pair_task is None:
            self._pair_task = self.hass.async_create_task(self._async_pair())
        if not self._pair_task.done():
            return self.async_show_progress(
                step_id="pairing",
                progress_action="pairing",
                progress_task=self._pair_task,
                description_placeholders={
                    "minutes": str(max(1, self._details[CONF_TIMEOUT] // 60))
                },
            )
        try:
            self._result = self._pair_task.result()
        except CommissionError as err:
            self._error = str(err)
        except Exception as err:
            _LOGGER.exception("Unexpected error while pairing")
            self._error = type(err).__name__
        self._pair_task = None
        return self.async_show_progress_done(next_step_id="finish")

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the entry, or offer to try again."""
        if self._result is None:
            if user_input is not None:
                self._error = None
                return await self.async_step_pairing()
            return self.async_show_form(
                step_id="finish",
                data_schema=vol.Schema({}),
                errors={"base": "pairing_failed"},
                description_placeholders={"error": self._error or "unknown error"},
            )
        result = self._result
        await self.async_set_unique_id(result.address, raise_on_progress=False)
        self._abort_if_unique_id_configured()
        name = self._details[CONF_NAME]
        return self.async_create_entry(
            title=name,
            data={
                CONF_ADDRESS: result.address,
                CONF_NAME: name,
                CONF_SAT: result.sat,
                CONF_CAT: result.cat,
                CONF_AUTH_MODE: AUTH_MODE_PAIRING,
                CONF_USER_ID: str(uuid.uuid4()),
                CONF_PROGRAMMING_CODE: self._details[CONF_PROGRAMMING_CODE],
            },
            options={
                CONF_POLL_INTERVAL: self._details[CONF_POLL_INTERVAL],
                CONF_CODE_LENGTH: self._details[CONF_CODE_LENGTH],
            },
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlowWithReload:
        return SchlageBleOptionsFlow()


class SchlageBleOptionsFlow(OptionsFlowWithReload):
    """Poll interval, code length and stored Programming Code."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        entry = self.config_entry
        if user_input is not None:
            code = str(user_input.get(CONF_PROGRAMMING_CODE) or "").strip()
            if code and not _valid_programming_code(code):
                errors[CONF_PROGRAMMING_CODE] = "invalid_programming_code"
            else:
                if code:
                    self.hass.config_entries.async_update_entry(
                        entry, data={**entry.data, CONF_PROGRAMMING_CODE: code}
                    )
                return self.async_create_entry(
                    data={
                        CONF_POLL_INTERVAL: int(user_input[CONF_POLL_INTERVAL]),
                        CONF_CODE_LENGTH: int(user_input[CONF_CODE_LENGTH]),
                    }
                )
        current = {**entry.data, **entry.options}
        schema = vol.Schema(
            {
                vol.Optional(
                    CONF_POLL_INTERVAL,
                    default=int(current.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)),
                ): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
                vol.Optional(
                    CONF_CODE_LENGTH,
                    default=int(current.get(CONF_CODE_LENGTH, DEFAULT_CODE_LENGTH)),
                ): vol.All(
                    vol.Coerce(int), vol.Range(min=MIN_CODE_LENGTH, max=MAX_CODE_LENGTH)
                ),
                vol.Optional(CONF_PROGRAMMING_CODE): PASSWORD,
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)
