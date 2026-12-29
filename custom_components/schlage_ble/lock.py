"""Lock platform for Schlage Sense BLE."""

from __future__ import annotations

from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import SchlageBleCoordinator


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Schlage Sense BLE lock entity."""
    coordinator: SchlageBleCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([SchlageBleLock(coordinator)])


class SchlageBleLock(CoordinatorEntity[SchlageBleCoordinator], LockEntity):
    """Representation of a Schlage Sense BLE deadbolt."""

    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, coordinator: SchlageBleCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.entry.entry_id}_lock"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.entry.entry_id)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            manufacturer="Schlage",
            model="Sense (BE479)",
            name=coordinator.lock_name,
        )

    @property
    def is_locked(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.lock.is_locked

    @property
    def is_jammed(self) -> bool | None:
        if self.coordinator.data is None:
            return None
        return self.coordinator.data.lock.is_jammed

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        if self.coordinator.data is None:
            return {}
        lock = self.coordinator.data.lock
        attrs: dict[str, Any] = {}
        if lock.lock_state is not None:
            attrs["lock_state"] = lock.lock_state.name
        if lock.operating_mode is not None:
            attrs["operating_mode"] = lock.operating_mode.name
        if lock.battery_low_state is not None:
            attrs["battery_low_state"] = lock.battery_low_state.name
        if self.coordinator.data.ble_source is not None:
            attrs["ble_source"] = self.coordinator.data.ble_source
        return attrs

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock the deadbolt."""
        await self.coordinator.async_set_locked(True)

    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock the deadbolt."""
        await self.coordinator.async_set_locked(False)
