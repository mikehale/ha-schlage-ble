"""Constants for Schlage Sense BLE."""

from __future__ import annotations

DOMAIN = "schlage_ble"

CONF_ADDRESS = "address"
CONF_NAME = "name"
CONF_SAT = "sat"
CONF_CAT = "cat"
CONF_AUTH_MODE = "auth_mode"
CONF_USER_ID = "user_id"
CONF_PROGRAMMING_CODE = "programming_code"

CONF_POLL_INTERVAL = "poll_interval"
CONF_CODE_LENGTH = "code_length"

AUTH_MODE_PAIRING = "pairing"
AUTH_MODE_TOKEN = "token"

DEFAULT_NAME = "Schlage Sense"
DEFAULT_POLL_INTERVAL = 300  # seconds; polling wakes the lock, so keep it gentle
DEFAULT_CODE_LENGTH = 4
MIN_CODE_LENGTH = 4
MAX_CODE_LENGTH = 8
BLE_TIMEOUT = 30.0

# Bluetooth SIG company identifier for Allegion (Schlage). The lock's own
# advertisement carries manufacturer data under this id. The lock's separate
# Apple HomeKit "SENSE" advertisements use rotating addresses and are ignored.
ALLEGION_COMPANY_ID = 0x013B

DEFAULT_PAIR_TIMEOUT = 300  # seconds to wait for the pairing window
DEFAULT_REPAIR_TIMEOUT = 900
MIN_TIMEOUT = 30
MAX_TIMEOUT = 3600

ATTR_DEVICE_ID = "device_id"
