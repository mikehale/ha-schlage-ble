# Schlage Sense BLE for Home Assistant

Local Bluetooth control of a **Schlage Sense (BE479)** deadbolt from Home Assistant, with no Schlage account and no cloud. It talks to the lock through Home Assistant's Bluetooth stack, so a local adapter or ESPHome Bluetooth proxies both work.

> Status: early. This was built and used with one BE479. Other Schlage models are not supported.

## Features

- Lock and unlock, plus lock state, battery level and Bluetooth signal strength.
- Pairing from the Home Assistant UI. You enter the lock's Programming Code in the config flow, and it is stored only in the config entry.
- Admin-only services:
  - `schlage_ble.add_code` (name, code)
  - `schlage_ble.delete_code` (code)
  - `schlage_ble.get_code_length`
  - `schlage_ble.set_code_length` (length, 4 to 8)
  - `schlage_ble.list_codes`
  - `schlage_ble.delete_all_codes` (confirm: true)
  - `schlage_ble.repair_lock` (optional programming_code, timeout)
- Example scripts for those services in [`examples/scripts.yaml`](examples/scripts.yaml).

## Requirements

- Home Assistant with the Bluetooth integration set up, and a connectable Bluetooth adapter or ESPHome Bluetooth proxy within range of the lock.
- Bluetooth LE support from `pyschlage` 2026.12.1. The BLE extra first shipped in `pyschlage` 2026.12.0. This integration also reads `Lock.lock_state`, which 2026.12.1 added, so 2026.12.0 is not enough.
- Home Assistant currently pins `pyschlage` 2026.11.x for the official Schlage cloud integration. Those releases have no BLE extra, and requiring `pyschlage[ble]==2026.12.1` conflicts with that pin. This repository vendors unmodified `pyschlage` 2026.12.1 under `custom_components/schlage_ble/vendor/` so the custom integration does not upgrade or replace Home Assistant's copy. The manifest installs the BLE extra dependencies `cbor2` and `pycryptodome`.

## Installation

**HACS (custom repository):** add this repository as a custom repository of type *Integration*, install *Schlage Sense BLE*, and restart Home Assistant.

**Manual:** copy `custom_components/schlage_ble` into your Home Assistant `config/custom_components/` directory and restart Home Assistant.

## Setup

1. Factory reset the lock. **A factory reset is required before pairing, and it wipes all keypad codes.** Add your codes again afterwards, at the keypad before pairing or with `schlage_ble.add_code` after pairing.
2. In Home Assistant, go to **Settings > Devices & services > Add integration > Schlage Sense BLE**. Pick the discovered lock, or enter its Bluetooth address.
3. Enter a name and the lock's six-digit **Programming Code**, printed on the sticker inside the battery cover. Submit. Home Assistant now listens for the pairing window.
4. At the lock, press the **Schlage logo**, enter the **Programming Code**, and press **0**. The lock has about 30 seconds of pairing mode.
5. When pairing finishes, the lock and its sensors appear as a device.

## Upgrading from version 1

Version 2 keys entities and the device by the config entry instead of the lock's Bluetooth address. On first start, `async_migrate_entry` upgrades a version 1 entry in place: the stored keys are kept, `poll_interval` moves to the options, the entity registry entries are migrated with `async_migrate_entries`, and the device keeps its registry entry and area. Entity ids do not change.

## Re-pairing

Call `schlage_ble.repair_lock` (or run the example script) **before** you reset the lock and start the pairing sequence. It listens for up to 15 minutes by default, pauses polling while it works, and saves the new keys into the existing config entry, so entity ids stay the same. If the Programming Code is stored in the entry you do not need to pass it. If the reset changed the lock's Bluetooth address and exactly one Schlage lock is visible, it follows the lock to the new address.

## Services

| Service | Fields | Notes |
| --- | --- | --- |
| `schlage_ble.add_code` | `name`, `code`, optional `device_id` | Admin only. Checks the code length. |
| `schlage_ble.delete_code` | `code`, optional `device_id` | Admin only. Deletes by code value. |
| `schlage_ble.get_code_length` | optional `device_id` | Admin only. Returns the lock's code length. |
| `schlage_ble.set_code_length` | `length`, optional `device_id` | Admin only. Sets 4 to 8 digits, reads it back, and updates the integration's code length option. **Warning: on a Sense, writing the code length erases every stored keypad code, even when you write the length it already has.** Add the codes again afterwards. |
| `schlage_ble.list_codes` | optional `device_id` | Admin only. Returns stored code names, not the codes. |
| `schlage_ble.delete_all_codes` | `confirm`, optional `device_id` | Admin only. Requires `confirm: true`. Deletes every keypad code; it cannot be undone. It works by reading the lock's code length and writing that same length back, because on a Sense, writing the code length erases all keypad codes. The code length itself stays the same. The lock's own delete-all command is not used, because a BE479 with firmware 004.031.000 rejects it with error 5 (unsupported). |
| `schlage_ble.repair_lock` | optional `programming_code`, `timeout`, `device_id` | Admin only. Runs in the background unless called with a response. |

All keypad-code services accept optional `include_replies: true` to include the lock's status replies and timing, with keypad codes and identifiers omitted.

`device_id` is only needed when more than one lock is configured. The expected code length (4 by default, 4 to 8) and the poll interval can be changed in the integration's options.

Access codes go over Bluetooth using the lock's uWeave access-code trait. pyschlage itself does not offer access-code management over Bluetooth, so this uses its lower-level session. Treat it as experimental and check the keypad after a change.

## Lessons learned

- **A factory reset is needed to pair, and it wipes keypad codes.** Plan to re-add codes after every pairing.
- **Start listening before you put the lock in pairing mode.** The window after Schlage logo + Programming Code + 0 lasts about 30 seconds. If Home Assistant is not already retrying, the window closes before it connects.
- **Do not restart Home Assistant right after pairing.** In testing, a restart about a minute after pairing was followed by the lock dropping the pairing within a few minutes. Reloading just this integration's config entry is what the re-pair service does instead.
- **Known limitation: cloud token after a slow battery swap.** After the batteries were out for a while, the lock later demanded a Cloud Access Token (CAT) minted by Schlage's cloud. Local pairing cannot supply that token, and the lock stopped accepting the locally paired session until it was factory reset and paired again. Swapping batteries quickly may avoid this, but that is not confirmed.
- **Setting the code length erases all keypad codes.** On a Sense BE479 with firmware 004.031.000, writing the keypad code length wiped every stored code, even when the length written was the one the lock already had. `schlage_ble.delete_all_codes` uses this on purpose. Do not call `schlage_ble.set_code_length` unless you mean to clear the codes.
- **The delete-all command is not supported on this lock.** The access-code delete-all command (trait 4, attribute 2) was rejected by a BE479 with firmware 004.031.000 with error 5 (unsupported).
- **Keypad programming is disabled after pairing.** Once the lock is paired, adding or changing codes at the keypad does not work, so manage codes with the services.
- **HomeKit advertisements are separate.** The lock also sends Apple HomeKit "SENSE" advertisements from rotating addresses. Those are not the Allegion advertisement this integration uses, and seeing "SENSE" does not mean the lock is reachable for local control. This integration only looks at advertisements with Allegion manufacturer data (Bluetooth company id 0x013B).

## Protocol notes and credits

- [dknowles2/pyschlage](https://github.com/dknowles2/pyschlage) provides the Bluetooth protocol implementation used here: the uWeave session, the GATT channel, and account-free commissioning (`pyschlage.ble.commission`) for the Sense BE479. Thank you to David Knowles and contributors.
- [huguesb/schlage-uweave](https://github.com/huguesb/schlage-uweave) documented the Schlage uWeave protocol and the local pairing exchange that pyschlage builds on.
- The lock speaks Google's uWeave protocol over BLE. Pairing uses the Programming Code to establish a local session key and then claims ownership, after which the lock issues the session tokens (SAT/CAT) that later connections use.

## License

MIT. See [LICENSE](LICENSE). Vendored pyschlage 2026.12.1 is Apache-2.0 licensed; see [`custom_components/schlage_ble/vendor/LICENSE`](custom_components/schlage_ble/vendor/LICENSE).
