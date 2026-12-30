"""Admin services for keypad codes and re-pairing."""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import voluptuous as vol
from homeassistant.components import persistent_notification
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.service import async_register_admin_service

from .commissioning import CommissionError, async_commission
from .const import (
    ATTR_DEVICE_ID,
    AUTH_MODE_PAIRING,
    CONF_ADDRESS,
    CONF_AUTH_MODE,
    CONF_CAT,
    CONF_NAME,
    CONF_PROGRAMMING_CODE,
    CONF_SAT,
    DEFAULT_NAME,
    DEFAULT_REPAIR_TIMEOUT,
    DOMAIN,
    MAX_CODE_LENGTH,
    MAX_TIMEOUT,
    MIN_CODE_LENGTH,
    MIN_TIMEOUT,
)
from .coordinator import SchlageBleCoordinator
from .diagnostics import diagnostics_service

_LOGGER = logging.getLogger(__name__)

SERVICE_ADD_CODE = "add_code"
SERVICE_DELETE_CODE = "delete_code"
SERVICE_REPAIR_LOCK = "repair_lock"
NOTIFY_ID = "schlage_ble_repair"

_repair_running = asyncio.Lock()


def _programming_code(value: Any) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise vol.Invalid("The Programming Code must be six digits")
    text = str(value).strip()
    if not re.fullmatch("[0-9]{6}", text):
        raise vol.Invalid("The Programming Code must be six digits")
    return text


def _name(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise vol.Invalid("Enter a name for the code")
    text = value.strip()
    if len(text.encode("utf-8")) > 32:
        raise vol.Invalid("The name must be at most 32 bytes")
    return text


def _code_text(value: Any) -> str:
    # Length is checked per lock against its configured code length.
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise vol.Invalid("The code must be digits")
    text = str(value).strip()
    if not re.fullmatch("[0-9]+", text):
        raise vol.Invalid("The code must be digits")
    return text


_TARGET = {vol.Optional(ATTR_DEVICE_ID): vol.Any(str, [str])}


def _length(value: Any) -> int:
    # The number selector may send an integral float.
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, str) and re.fullmatch("[0-9]", value.strip()):
        value = int(value.strip())
    if type(value) is not int or not MIN_CODE_LENGTH <= value <= MAX_CODE_LENGTH:
        raise vol.Invalid(
            f"The code length must be {MIN_CODE_LENGTH} to {MAX_CODE_LENGTH} digits"
        )
    return value


def _boolean(value: Any) -> bool:
    if type(value) is not bool:
        raise vol.Invalid("Expected true or false")
    return value


def _confirm(value: Any) -> bool:
    if value is not True:
        raise vol.Invalid("Set confirm to true to delete every keypad code on the lock")
    return True


_CODE_OPTIONS: dict[Any, Any] = {
    **_TARGET,
    vol.Optional("include_replies"): _boolean,
}

ADD_SCHEMA = vol.Schema(
    {vol.Required("name"): _name, vol.Required("code"): _code_text, **_CODE_OPTIONS}
)
DELETE_SCHEMA = vol.Schema({vol.Required("code"): _code_text, **_CODE_OPTIONS})
GET_LENGTH_SCHEMA = vol.Schema({**_CODE_OPTIONS})
SET_LENGTH_SCHEMA = vol.Schema({vol.Required("length"): _length, **_CODE_OPTIONS})
DELETE_ALL_SCHEMA = vol.Schema({vol.Required("confirm"): _confirm, **_CODE_OPTIONS})
REPAIR_SCHEMA = vol.Schema(
    {
        vol.Optional("programming_code"): _programming_code,
        vol.Optional("timeout", default=DEFAULT_REPAIR_TIMEOUT): vol.All(
            vol.Coerce(int), vol.Range(min=MIN_TIMEOUT, max=MAX_TIMEOUT)
        ),
        **_TARGET,
    }
)


def _entries(hass: HomeAssistant) -> list[ConfigEntry]:
    return list(hass.config_entries.async_entries(DOMAIN))


def _resolve_entry(hass: HomeAssistant, call: ServiceCall) -> ConfigEntry:
    """Find the target config entry from device_id, or the only entry."""
    device_ids = call.data.get(ATTR_DEVICE_ID)
    if device_ids:
        if isinstance(device_ids, str):
            device_ids = [device_ids]
        registry = dr.async_get(hass)
        entry_ids: set[str] = set()
        for device_id in device_ids:
            device = registry.async_get(device_id)
            if device is None:
                raise ServiceValidationError(f"Unknown device {device_id}")
            entry_ids.update(
                eid
                for eid in device.config_entries
                if (e := hass.config_entries.async_get_entry(eid)) is not None
                and e.domain == DOMAIN
            )
        if len(entry_ids) != 1:
            raise ServiceValidationError("Choose exactly one Schlage Sense BLE lock")
        entry = hass.config_entries.async_get_entry(entry_ids.pop())
        assert entry is not None
        return entry
    entries = _entries(hass)
    if not entries:
        raise ServiceValidationError("No Schlage Sense BLE lock is configured")
    if len(entries) > 1:
        raise ServiceValidationError(
            "More than one lock is configured; set device_id to choose one"
        )
    return entries[0]


def _coordinator(hass: HomeAssistant, entry: ConfigEntry) -> SchlageBleCoordinator:
    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    if coordinator is None:
        raise HomeAssistantError("The lock integration is not loaded")
    return coordinator


def _check_length(coordinator: SchlageBleCoordinator, code: str) -> None:
    if len(code) != coordinator.code_length:
        raise ServiceValidationError(
            f"The code must be {coordinator.code_length} digits"
        )


def _notify(hass: HomeAssistant, title: str, message: str) -> None:
    persistent_notification.async_create(
        hass, message, title=title, notification_id=NOTIFY_ID
    )


async def async_repair_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    programming_code: str | None,
    listen_seconds: int,
) -> dict[str, Any]:
    """Re-pair a configured lock and save the new keys in its config entry."""
    if _repair_running.locked():
        raise ServiceValidationError("A re-pair is already running")
    async with _repair_running:
        code = programming_code or entry.data.get(CONF_PROGRAMMING_CODE)
        if not code:
            raise ServiceValidationError(
                "No Programming Code is stored for this lock; pass programming_code"
            )
        code = _programming_code(code)
        name = entry.data.get(CONF_NAME, DEFAULT_NAME)

        # Pause polling so nothing else uses the lock's single BLE connection.
        was_loaded = entry.state is ConfigEntryState.LOADED
        if was_loaded:
            await hass.config_entries.async_unload(entry.entry_id)

        _notify(
            hass,
            f"{name}: re-pair listening",
            "Factory reset the lock first (this wipes its keypad codes). Then "
            "press Schlage logo, Programming Code, 0. Listening for up to "
            f"{max(1, listen_seconds // 60)} minute(s).",
        )
        try:
            result = await async_commission(
                hass,
                entry.data[CONF_ADDRESS],
                code,
                listen_seconds,
                name=name,
                allow_address_change=True,
            )
        except CommissionError as err:
            _LOGGER.error("Re-pair of %s failed: %s", name, err)
            _notify(
                hass,
                f"{name}: re-pair failed",
                f"{err}. The saved keys were not changed.",
            )
            if was_loaded:
                await hass.config_entries.async_setup(entry.entry_id)
            return {"ok": False, "error": str(err)}
        except BaseException:
            if was_loaded:
                await hass.config_entries.async_setup(entry.entry_id)
            raise

        hass.config_entries.async_update_entry(
            entry,
            data={
                **entry.data,
                CONF_ADDRESS: result.address,
                CONF_SAT: result.sat,
                CONF_CAT: result.cat,
                CONF_AUTH_MODE: AUTH_MODE_PAIRING,
                CONF_PROGRAMMING_CODE: code,
            },
            unique_id=result.address,
        )
        # Reload this entry with the new keys. Never restart Home Assistant
        # right after pairing.
        await hass.config_entries.async_reload(entry.entry_id)
        _LOGGER.info(
            "Re-pair of %s succeeded; new keys saved in the config entry", name
        )
        _notify(
            hass,
            f"{name}: paired",
            "The lock is paired again and the new keys are saved. "
            "Do not restart Home Assistant yet. Re-add keypad codes with add_code.",
        )
        return {"ok": True, "attempts": result.attempts}


def async_register_services(hass: HomeAssistant) -> None:
    """Register the admin-only services once."""
    if hass.services.has_service(DOMAIN, SERVICE_REPAIR_LOCK):
        return

    async def add_code(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        code = call.data["code"]
        _check_length(coordinator, code)
        return await coordinator.async_add_code(call.data["name"], code)

    async def delete_code(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        code = call.data["code"]
        _check_length(coordinator, code)
        return await coordinator.async_delete_code(code)

    async def repair_lock(call: ServiceCall) -> dict[str, Any] | None:
        entry = _resolve_entry(hass, call)
        code = call.data.get("programming_code")
        timeout = call.data.get("timeout", DEFAULT_REPAIR_TIMEOUT)
        if call.return_response:
            return await async_repair_entry(hass, entry, code, timeout)

        # Run in the background so a script can start listening and the user
        # can then put the lock in pairing mode.
        async def run() -> None:
            try:
                await async_repair_entry(hass, entry, code, timeout)
            except ServiceValidationError as err:
                _LOGGER.warning("Re-pair not started: %s", err)
            except Exception:
                _LOGGER.exception("Re-pair failed unexpectedly")

        hass.async_create_background_task(run(), "schlage_ble_repair_lock")
        return None

    async def get_code_length(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        return await coordinator.async_get_code_length()

    async def set_code_length(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        return await coordinator.async_set_code_length(call.data["length"])

    async def delete_all_codes(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        return await coordinator.async_delete_all_codes(
            confirm=call.data.get("confirm") is True
        )

    async def list_codes(call: ServiceCall) -> dict[str, Any]:
        coordinator = _coordinator(hass, _resolve_entry(hass, call))
        return await coordinator.async_list_codes()

    for service, handler, schema, response in (
        (SERVICE_ADD_CODE, add_code, ADD_SCHEMA, SupportsResponse.OPTIONAL),
        (SERVICE_DELETE_CODE, delete_code, DELETE_SCHEMA, SupportsResponse.OPTIONAL),
        ("get_code_length", get_code_length, GET_LENGTH_SCHEMA, SupportsResponse.ONLY),
        (
            "set_code_length",
            set_code_length,
            SET_LENGTH_SCHEMA,
            SupportsResponse.OPTIONAL,
        ),
        (
            "delete_all_codes",
            delete_all_codes,
            DELETE_ALL_SCHEMA,
            SupportsResponse.OPTIONAL,
        ),
        ("list_codes", list_codes, GET_LENGTH_SCHEMA, SupportsResponse.ONLY),
    ):
        async_register_admin_service(
            hass,
            DOMAIN,
            service,
            diagnostics_service(handler),
            schema=schema,
            supports_response=response,
        )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_REPAIR_LOCK,
        repair_lock,
        schema=REPAIR_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
