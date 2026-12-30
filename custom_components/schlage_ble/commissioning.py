"""Pairing (commissioning) of a Schlage Sense BE479, fully inside Home Assistant.

Pairing was tested only after a factory reset, which erased all keypad codes.
Start listening before putting the lock in pairing mode (Schlage logo,
Programming Code, 0). This module keeps trying to connect until the lock
answers in pairing mode, then pairs and claims ownership through
pyschlage.ble.commission.

Checkpoints live only in memory for the duration of one run. The resulting
keys are returned to the caller, which stores them in the config entry.
Nothing is written to disk.
"""

from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass, field

from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from homeassistant.components import bluetooth
from homeassistant.core import HomeAssistant

from .const import ALLEGION_COMPANY_ID, BLE_TIMEOUT

_LOGGER = logging.getLogger(__name__)

RETRY_DELAY = 1.5


class CommissionError(Exception):
    """Pairing did not complete. The message is safe to show to the user."""


@dataclass
class CommissionResult:
    """Keys produced by a successful pairing."""

    address: str
    sat: str = field(repr=False)
    cat: str = field(repr=False)
    attempts: int = 0


def allegion_addresses(hass: HomeAssistant) -> dict[str, str | None]:
    """Return addresses of devices advertising Allegion manufacturer data."""
    found: dict[str, str | None] = {}
    try:
        return _allegion_addresses(hass, found)
    except RuntimeError:
        # Bluetooth is not set up.
        return found


def _allegion_addresses(
    hass: HomeAssistant, found: dict[str, str | None]
) -> dict[str, str | None]:
    for connectable in (True, False):
        for info in bluetooth.async_discovered_service_info(hass, connectable):
            if ALLEGION_COMPANY_ID in (info.manufacturer_data or {}):
                found.setdefault(info.address.upper(), info.name)
    return found


def _find_device(hass: HomeAssistant, address: str):
    device = bluetooth.async_ble_device_from_address(hass, address, connectable=True)
    if device is None:
        device = bluetooth.async_ble_device_from_address(
            hass, address, connectable=False
        )
    return device


async def async_commission(
    hass: HomeAssistant,
    address: str,
    programming_code: str,
    listen_seconds: float,
    *,
    name: str = "Schlage Sense",
    allow_address_change: bool = False,
) -> CommissionResult:
    """Wait for the pairing window, pair, claim ownership and return the keys.

    :param address: Last known Bluetooth address of the lock.
    :param programming_code: The lock's six-digit Programming Code.
    :param listen_seconds: Seconds to keep retrying before giving up.
    :param allow_address_change: If the lock is not visible at the saved
        address, follow it to a new address when exactly one Allegion device
        is seen (a factory reset can change the address).
    :raises CommissionError: On timeout or a failure after pairing started.
    """
    from .vendor.pyschlage.ble import Pairing, commission
    from .vendor.pyschlage.ble.backend import GattChannel

    target = address.upper()
    checkpoint: Pairing | None = None

    async def save(pairing: Pairing) -> None:
        nonlocal checkpoint
        checkpoint = pairing

    @asynccontextmanager
    async def connect():
        device = _find_device(hass, target)
        if device is None:
            raise CommissionError("lock not visible to any Bluetooth scanner")
        client = await establish_connection(
            BleakClientWithServiceCache, device, name, max_attempts=1
        )
        channel = GattChannel(client, timeout=BLE_TIMEOUT)
        try:
            await channel.start()
            yield channel
        finally:
            with suppress(Exception):
                await channel.stop()
            with suppress(Exception):
                await client.disconnect()

    deadline = time.monotonic() + listen_seconds
    attempt = 0
    while True:
        attempt += 1
        if (
            allow_address_change
            and checkpoint is None
            and _find_device(hass, target) is None
        ):
            seen = allegion_addresses(hass)
            if len(seen) == 1:
                (new_address,) = seen
                if new_address != target:
                    _LOGGER.info(
                        "Lock not visible at its saved address; using the only "
                        "Allegion advertisement seen, %s",
                        new_address,
                    )
                    target = new_address
        try:
            if checkpoint is None:
                result = await commission(
                    connect, save, programming_code=programming_code
                )
            elif checkpoint.stage == "paired":
                result = await commission(connect, save, saved=checkpoint)
            elif checkpoint.stage == "ready":
                result = checkpoint
            else:
                raise CommissionError(
                    f"pairing stopped at stage {checkpoint.stage}; "
                    "factory reset the lock and start again"
                )
            if result.stage != "ready":
                raise CommissionError("pairing ended without usable keys")
            _LOGGER.info("Pairing complete for %s after %s attempt(s)", target, attempt)
            return CommissionResult(target, result.sat, result.cat, attempt)
        except CommissionError:
            raise
        except ValueError as err:
            raise CommissionError(str(err)) from None
        except Exception as err:  # noqa: BLE001
            stage = checkpoint.stage if checkpoint is not None else None
            _LOGGER.debug(
                "Pairing attempt %s failed: %s: %s (stage=%s)",
                attempt,
                type(err).__name__,
                err,
                stage,
            )
            if stage in ("pairing", "claiming"):
                raise CommissionError(
                    f"failed after pairing started (stage {stage}): "
                    f"{type(err).__name__}. Factory reset the lock and start again"
                ) from None
            if time.monotonic() >= deadline:
                raise CommissionError(
                    f"timed out after {int(listen_seconds)} s and "
                    f"{attempt} attempt(s); "
                    "was the lock put in pairing mode?"
                ) from None
            await asyncio.sleep(RETRY_DELAY)
