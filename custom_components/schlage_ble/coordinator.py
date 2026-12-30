"""DataUpdateCoordinator for Schlage Sense BLE."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import uuid4

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    AUTH_MODE_PAIRING,
    BLE_TIMEOUT,
    CONF_ADDRESS,
    CONF_AUTH_MODE,
    CONF_CAT,
    CONF_CODE_LENGTH,
    CONF_NAME,
    CONF_POLL_INTERVAL,
    CONF_SAT,
    CONF_USER_ID,
    DEFAULT_CODE_LENGTH,
    DEFAULT_NAME,
    DEFAULT_POLL_INTERVAL,
    DOMAIN,
    MAX_CODE_LENGTH,
    MIN_CODE_LENGTH,
)
from .diagnostics import capture_replies
from .vendor import pyschlage
from .vendor.pyschlage.aio.lock import Lock
from .vendor.pyschlage.ble import uweave
from .vendor.pyschlage.exceptions import BleSessionError, UWeaveError

_LOGGER = logging.getLogger(__name__)

BleOperation = Callable[[Any, Lock], Awaitable[Lock]]


class AccessCodeError(ServiceValidationError):
    """The lock refused or could not complete an access code change."""


@dataclass
class SchlageBleData:
    """State snapshot from a Schlage BLE lock."""

    lock: Lock
    rssi: int | None = None
    ble_source: str | None = None


class SchlageBleCoordinator(DataUpdateCoordinator[SchlageBleData]):
    """Coordinator that polls and controls a Schlage lock over HA Bluetooth."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        data = {**entry.data, **entry.options}
        self.address: str = entry.data[CONF_ADDRESS].upper()
        self.lock_name: str = entry.data.get(CONF_NAME, DEFAULT_NAME)
        self._sat: str = entry.data[CONF_SAT]
        self._cat: str = entry.data[CONF_CAT]
        self._user_id: str = entry.data[CONF_USER_ID]
        self.code_length: int = int(data.get(CONF_CODE_LENGTH, DEFAULT_CODE_LENGTH))
        mode_str: str = entry.data.get(CONF_AUTH_MODE, AUTH_MODE_PAIRING)
        self._auth_mode = (
            pyschlage.ble.AuthMode.PAIRING
            if mode_str == AUTH_MODE_PAIRING
            else pyschlage.ble.AuthMode.TOKEN
        )
        # The lock accepts one BLE connection at a time; serialize every session.
        self._ble_lock = asyncio.Lock()
        self._snapshot = Lock(
            device_id=self.address,
            name=self.lock_name,
            model_name="BE479",
        )
        poll_seconds = int(data.get(CONF_POLL_INTERVAL, DEFAULT_POLL_INTERVAL))

        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{self.address}",
            update_interval=timedelta(seconds=poll_seconds),
        )

    def _get_adv_info(self) -> tuple[int | None, str | None]:
        """Return latest RSSI and scanner source from HA Bluetooth cache."""
        info = bluetooth.async_last_service_info(
            self.hass, self.address, connectable=True
        )
        if info is None:
            info = bluetooth.async_last_service_info(
                self.hass, self.address, connectable=False
            )
        if info is None:
            return None, None
        return info.rssi, info.source

    async def async_run_ble(self, fn: BleOperation) -> Lock:
        """Open a BLE session through HA's Bluetooth stack, run fn, disconnect.

        Sessions are serialized so polling, lock commands and access code
        changes never overlap.
        """
        async with self._ble_lock:
            ble_device = bluetooth.async_ble_device_from_address(
                self.hass, self.address, connectable=True
            )
            if ble_device is None:
                raise UpdateFailed(
                    f"Lock {self.address} is not currently visible via any "
                    "connectable Bluetooth scanner"
                )

            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self.lock_name,
                max_attempts=3,
            )
            try:
                async with pyschlage.ble.connect(
                    client,
                    sat=self._sat,
                    cat=self._cat,
                    user_id=self._user_id,
                    auth_mode=self._auth_mode,
                    timeout=BLE_TIMEOUT,
                ) as backend:
                    self._snapshot = await fn(backend, self._snapshot)
                    return self._snapshot
            finally:
                try:
                    await client.disconnect()
                except Exception:
                    _LOGGER.debug(
                        "Ignoring disconnect error for %s", self.address, exc_info=True
                    )

    def _publish(self, snapshot: Lock) -> None:
        rssi, source = self._get_adv_info()
        self.async_set_updated_data(
            SchlageBleData(lock=snapshot, rssi=rssi, ble_source=source)
        )

    async def _async_update_data(self) -> SchlageBleData:
        """Read current lock state and battery over BLE."""
        try:
            snapshot = await self.async_run_ble(
                lambda backend, snap: backend.get_state(snap)
            )
        except (BleSessionError, UWeaveError, TimeoutError, OSError) as err:
            raise UpdateFailed(
                f"Error reading Schlage BLE lock {self.address}: {err}"
            ) from err
        except UpdateFailed:
            raise
        except Exception as err:
            raise UpdateFailed(
                f"Unexpected BLE error for {self.address}: {err}"
            ) from err
        rssi, source = self._get_adv_info()
        return SchlageBleData(lock=snapshot, rssi=rssi, ble_source=source)

    async def async_set_locked(self, locked: bool) -> None:
        """Send a lock or unlock command over BLE and update coordinator data."""
        snapshot = await self.async_run_ble(
            lambda backend, snap: backend.set_locked(snap, locked)
        )
        self._publish(snapshot)

    async def async_add_code(self, name: str, code: str) -> dict[str, Any]:
        """Add a keypad code."""
        return await self._async_change_code(code, name)

    async def async_delete_code(self, code: str) -> dict[str, Any]:
        """Delete the keypad code with this value."""
        return await self._async_change_code(code, None)

    async def _async_change_code(self, code: str, name: str | None) -> dict[str, Any]:
        result: dict[str, Any] = {}
        expected = self.code_length

        async def operation(backend: Any, snapshot: Lock) -> Lock:
            # pyschlage has no public access-code API over BLE; use the session.
            session = backend._session
            if name is not None:
                length = await session.read_trait(
                    uweave.TRAIT_LOCK_CONFIG, 15, method_id=uweave.METHOD_2
                )
                if type(length) is int and length == 0:
                    # Not set yet: set it to the configured length.
                    await session.call(
                        uweave.encode_request(
                            uweave.API_TRAIT,
                            uweave.METHOD_2,
                            {0: uweave.TRAIT_LOCK_CONFIG, 1: 14, 2: {0: expected}},
                        )
                    )
                    length = expected
                if type(length) is not int or length != expected:
                    raise AccessCodeError(
                        f"The lock reports a code length of {length!r}, but this "
                        f"integration is configured for {expected}-digit codes; "
                        "nothing was added"
                    )
                result["code_length"] = length
                record = uweave.encode_request(
                    uweave.API_TRAIT,
                    uweave.METHOD_3,
                    {
                        0: uweave.TRAIT_ACCESS_CODE,
                        1: 0,
                        2: {0: uuid4().bytes, 1: name, 2: int(code), 5: 0},
                    },
                )
            else:
                record = uweave.encode_request(
                    uweave.API_TRAIT,
                    uweave.METHOD_2,
                    {0: uweave.TRAIT_ACCESS_CODE, 1: 1, 2: {2: int(code)}},
                )
            reply = await session._exchange(record)
            if not isinstance(reply, dict):
                raise AccessCodeError(
                    "The lock sent an unexpected reply; check the keypad before "
                    "trying again"
                )
            uweave.command_result(reply)
            result["ok"] = True
            return snapshot

        try:
            await self.async_run_ble(capture_replies(operation))
        except AccessCodeError:
            raise
        except UWeaveError as err:
            raise HomeAssistantError(
                f"The lock reported an error (code {getattr(err, 'code', None)})"
            ) from None
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(
                f"The keypad code request failed ({type(err).__name__}). "
                "Do not repeat it until you have checked the keypad."
            ) from None
        _LOGGER.info(
            "Keypad code %s on %s",
            "added" if name is not None else "deleted",
            self.lock_name,
        )
        return result

    async def _async_code_operation(
        self, operation: Callable[[Any, dict[str, Any]], Awaitable[None]]
    ) -> dict[str, Any]:
        """Run a keypad operation and map failures to errors without secrets."""
        result: dict[str, Any] = {}

        async def run(backend: Any, snapshot: Lock) -> Lock:
            await operation(backend._session, result)
            return snapshot

        try:
            await self.async_run_ble(capture_replies(run))
        except AccessCodeError:
            raise
        except UWeaveError as err:
            raise HomeAssistantError(
                f"The lock reported an error (code {getattr(err, 'code', None)})"
            ) from None
        except Exception as err:  # noqa: BLE001
            raise HomeAssistantError(
                f"The keypad code request failed ({type(err).__name__}). "
                "Do not repeat it until you have checked the keypad."
            ) from None
        result["ok"] = True
        return result

    async def async_get_code_length(self) -> dict[str, Any]:
        """Read the number of digits in the lock's keypad codes."""

        async def operation(session: Any, result: dict[str, Any]) -> None:
            result["code_length"] = await _read_code_length(session)
            result["configured_code_length"] = self.code_length

        return await self._async_code_operation(operation)

    async def async_set_code_length(self, length: int) -> dict[str, Any]:
        """Set the keypad code length and synchronize the integration option."""
        if type(length) is not int or not MIN_CODE_LENGTH <= length <= MAX_CODE_LENGTH:
            raise ServiceValidationError(
                f"The code length must be {MIN_CODE_LENGTH} to {MAX_CODE_LENGTH} digits"
            )

        async def operation(session: Any, result: dict[str, Any]) -> None:
            await _write_command(
                session,
                uweave.encode_request(
                    uweave.API_TRAIT,
                    uweave.METHOD_2,
                    {0: uweave.TRAIT_LOCK_CONFIG, 1: 14, 2: {0: length}},
                ),
            )
            actual = await _read_code_length(session)
            if actual != length:
                raise AccessCodeError(
                    f"The lock reports a code length of {actual}, "
                    f"but {length} was requested"
                )
            result["code_length"] = actual

        result = await self._async_code_operation(operation)
        if self.code_length != length:
            self.code_length = length
            self.hass.config_entries.async_update_entry(
                self.entry,
                options={**self.entry.options, CONF_CODE_LENGTH: length},
            )
        _LOGGER.info("Keypad code length set to %s on %s", length, self.lock_name)
        return result

    async def async_delete_all_codes(self, *, confirm: bool = False) -> dict[str, Any]:
        """Delete every keypad code on the lock."""
        if confirm is not True:
            raise ServiceValidationError(
                "Set confirm to true to delete every keypad code on the lock"
            )

        # A Sense BE479 (firmware 004.031.000) rejects the access-code
        # "delete all" command (trait 4, attribute 2) as unsupported. On the
        # same lock, writing the keypad code length, even the length it
        # already has, erases every stored keypad code. So delete all codes
        # by reading the current length and writing it back unchanged.
        async def operation(session: Any, result: dict[str, Any]) -> None:
            length = await _read_code_length(session)
            if not MIN_CODE_LENGTH <= length <= MAX_CODE_LENGTH:
                raise AccessCodeError(
                    f"The lock reports a code length of {length}, outside "
                    f"{MIN_CODE_LENGTH} to {MAX_CODE_LENGTH}; nothing was deleted"
                )
            await _write_command(
                session,
                uweave.encode_request(
                    uweave.API_TRAIT,
                    uweave.METHOD_2,
                    {0: uweave.TRAIT_LOCK_CONFIG, 1: 14, 2: {0: length}},
                ),
            )
            actual = await _read_code_length(session)
            if actual != length:
                raise AccessCodeError(
                    f"The lock reports a code length of {actual} after the "
                    f"delete, but it was {length} before; check the keypad"
                )
            result["code_length"] = actual
            result["method"] = "rewrite_code_length"
            result["detail"] = (
                "Deleted every keypad code by writing the lock's current "
                f"code length ({actual}) back to the lock. The code length "
                "is unchanged."
            )

        result = await self._async_code_operation(operation)
        if self.code_length != result["code_length"]:
            self.code_length = result["code_length"]
            self.hass.config_entries.async_update_entry(
                self.entry,
                options={**self.entry.options, CONF_CODE_LENGTH: self.code_length},
            )
        _LOGGER.info("All keypad codes deleted on %s", self.lock_name)
        return result

    async def async_list_codes(self) -> dict[str, Any]:
        """List the names of stored keypad codes without returning the codes."""

        async def operation(session: Any, result: dict[str, Any]) -> None:
            names: list[str] = []
            result["names"] = names
            length = await _read_code_length(session)
            if length == 0:
                result["count"] = 0
                return
            cursor = await session.call(
                uweave.encode_request(
                    uweave.API_TRAIT,
                    uweave.METHOD_3,
                    {0: uweave.TRAIT_ACCESS_CODE, 1: 6, 2: {0: 0}},
                )
            )
            result["cursor"] = cursor if type(cursor) is int else None
            # The cursor check can report 0 when one code exists, so always
            # try to read the first record.
            for index in range(250):
                try:
                    record = await session.call(
                        uweave.encode_request(
                            uweave.API_TRAIT,
                            uweave.METHOD_GET,
                            {0: uweave.TRAIT_ACCESS_CODE, 1: 5},
                        )
                    )
                except UWeaveError as err:
                    if index == 0 and type(cursor) is int and cursor == 0:
                        result["complete"] = False
                        result["read_error"] = getattr(err, "code", None)
                        result["count"] = 0
                        return
                    raise
                if not isinstance(record, dict) or not (
                    0 in record or 1 in record or 2 in record
                ):
                    if index == 0 and type(cursor) is int and cursor == 0:
                        result["complete"] = False
                        result["count"] = 0
                        return
                    raise AccessCodeError(
                        "The lock sent an unexpected keypad code record"
                    )
                name = record.get(1)
                names.append(name if isinstance(name, str) else "")
                more = record.get(10, 0)
                if type(more) is not int or more <= 0:
                    result["count"] = len(names)
                    result["complete"] = True
                    return
            raise AccessCodeError("The lock returned too many keypad code records")

        return await self._async_code_operation(operation)


async def _read_code_length(session: Any) -> int:
    length = await session.read_trait(
        uweave.TRAIT_LOCK_CONFIG, 15, method_id=uweave.METHOD_2
    )
    if type(length) is not int:
        raise AccessCodeError("The lock sent an unexpected code length")
    return length


async def _write_command(session: Any, record: bytes) -> None:
    reply = await session._exchange(record)
    if not isinstance(reply, dict):
        raise AccessCodeError(
            "The lock sent an unexpected reply; check the keypad before trying again"
        )
    uweave.command_result(reply)
