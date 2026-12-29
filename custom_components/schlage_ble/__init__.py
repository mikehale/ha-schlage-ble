"""Schlage Sense BLE integration."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH

from .const import (
    CONF_ADDRESS,
    CONF_CODE_LENGTH,
    CONF_POLL_INTERVAL,
    DEFAULT_CODE_LENGTH,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
)
from .coordinator import SchlageBleCoordinator
from .services import async_register_services

PLATFORMS: list[Platform] = [Platform.LOCK, Platform.SENSOR]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register the integration's admin services."""
    async_register_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Schlage Sense BLE from a config entry."""
    coordinator = SchlageBleCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id, None)
    return unload_ok


# Version 1 entries (the original private build) keyed entities and the device
# by the lock's Bluetooth address, and kept poll_interval in entry.data.
_V1_ENTITY_SUFFIXES = {"lock": "lock", "battery": "battery", "rssi": "rssi"}


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate a version 1 config entry to version 2 in place."""
    if entry.version > 2:
        return False
    if entry.version == 1:
        address = str(entry.data[CONF_ADDRESS]).upper()
        new_ids = {
            f"{address}_{old}": f"{entry.entry_id}_{new}"
            for old, new in _V1_ENTITY_SUFFIXES.items()
        }

        def _migrate_entity(reg_entry: er.RegistryEntry) -> dict[str, str] | None:
            if (new := new_ids.get(reg_entry.unique_id)) is not None:
                return {"new_unique_id": new}
            return None

        await er.async_migrate_entries(hass, entry.entry_id, _migrate_entity)

        dev_reg = dr.async_get(hass)
        device = next(
            (
                d
                for d in dr.async_entries_for_config_entry(dev_reg, entry.entry_id)
                if (DOMAIN, address) in d.identifiers
                or (CONNECTION_BLUETOOTH, address) in d.connections
            ),
            None,
        )
        if device is not None and (DOMAIN, entry.entry_id) not in device.identifiers:
            dev_reg.async_update_device(
                device.id, new_identifiers={(DOMAIN, entry.entry_id)}
            )

        data = dict(entry.data)
        options = dict(entry.options)
        options.setdefault(
            CONF_POLL_INTERVAL, data.pop(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL)
        )
        options.setdefault(CONF_CODE_LENGTH, DEFAULT_CODE_LENGTH)
        hass.config_entries.async_update_entry(
            entry, data=data, options=options, version=2
        )
    return True
