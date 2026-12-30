# Schlage Sense BLE for Home Assistant

Local Bluetooth control of a **Schlage Sense (BE479)** deadbolt from Home Assistant, with no Schlage account and no cloud. It talks to the lock through Home Assistant's Bluetooth stack, so a local adapter or ESPHome Bluetooth proxies both work.

> Status: early. Hardware testing used one BE479 with firmware 004.031.000. Pairing and `repair_lock` were run on `3d0bf07`; the earlier checks used earlier builds. Other Schlage models are not supported.

## Features

Proven on that lock on 29 Dec 2026:

- Lock, unlock, and lock state.
- Bluetooth signal strength.
- Version 1 to version 2 config-entry migration that kept entity ids, the device, and its area.
- Admin-only keypad services: `add_code`, `delete_code`, `list_codes` (names only), `get_code_length`, `set_code_length` at lengths 4 and 6, and `delete_all_codes` with `confirm: true`.
- Config-flow pairing, and `schlage_ble.repair_lock` on `3d0bf07`.

Also present, but not proven on this lock:

- A battery sensor. On the tested lock it stayed `unknown` all evening, so battery level is not reported there. The entity is left in place and may stay unknown.
- Following the lock to a new Bluetooth address after a reset. The address did not change in the tested reset.
- Code lengths 5, 7, and 8, and a lock length of 0.
- Example scripts in [`examples/scripts.yaml`](examples/scripts.yaml).

## Requirements

- Home Assistant with the Bluetooth integration set up, and a connectable Bluetooth adapter or ESPHome Bluetooth proxy within range of the lock.
- Bluetooth LE support from `pyschlage` 2026.12.1. The BLE extra first shipped in `pyschlage` 2026.12.0. This integration also reads `Lock.lock_state`, which 2026.12.1 added, so 2026.12.0 is not enough.
- Home Assistant currently pins `pyschlage` 2026.11.x for the official Schlage cloud integration. Those releases have no BLE extra, and requiring `pyschlage[ble]==2026.12.1` conflicts with that pin. This repository vendors unmodified `pyschlage` 2026.12.1 under `custom_components/schlage_ble/vendor/` so the custom integration does not upgrade or replace Home Assistant's copy. The manifest installs the BLE extra dependencies `cbor2` and `pycryptodome`.

## Installation

**Manual (used for the hardware test):** copy `custom_components/schlage_ble` into your Home Assistant `config/custom_components/` directory and restart Home Assistant.

**HACS (custom repository):** add this repository as a custom repository of type *Integration*, install *Schlage Sense BLE*, and restart Home Assistant. This install path has not been tried on the test system. CI validates the HACS metadata.

## Setup

Config-flow pairing was run on `3d0bf07`: after the entry was deleted, Bluetooth discovery offered the lock, the pair step listened, and pairing created the entry.

1. Factory reset the lock. Every pairing in testing followed a factory reset, and the reset wiped the keypad codes each time. Pairing without a reset was not tried. Add your codes again afterwards, at the keypad before pairing or with `schlage_ble.add_code` after pairing.
2. In Home Assistant, go to **Settings > Devices & services > Add integration > Schlage Sense BLE**. Pick the discovered lock, or enter its Bluetooth address.
3. Enter a name and the lock's six-digit **Programming Code**, printed on the sticker inside the battery cover. Submit. Home Assistant now listens for the pairing window.
4. At the lock, press the **Schlage logo**, enter the **Programming Code**, and press **0**. Start listening on the pair step before putting the lock in pairing mode.
5. When pairing finishes, the lock and its sensors appear as a device. A fresh add names entities after the device's area (for example `lock.<area>_<name>`) when the device keeps an area. Rename them if automations used the old ids. After both tested factory resets, the lock reported `lock_state` `UNKNOWN`. After the first reset, that changed to a real state once the bolt was moved at the door.

## Upgrading from version 1

Version 2 keys entities and the device by the config entry instead of the lock's Bluetooth address. On first start, `async_migrate_entry` upgrades a version 1 entry in place: the stored keys are kept, `poll_interval` moves to the options, the entity registry entries are migrated with `async_migrate_entries`, and the device keeps its registry entry and area. Entity ids do not change. This migration was run on the tested lock.

## Re-pairing

Call `schlage_ble.repair_lock` (or run the example script) **before** you reset the lock and start pairing. On `3d0bf07` it was armed before a factory reset, caught the lock after Schlage logo + Programming Code + 0, and saved the new keys into the existing entry. Entity ids, the device, and its area stayed the same, and the Programming Code was stored in the entry.

An entry created before the Programming Code was stored, such as one migrated from version 1, has no code. The first `repair_lock` on that entry must pass `programming_code`; after that it is stored. Following the lock to a new Bluetooth address after a reset is still untested, because the address did not change.

## Services

| Service | Fields | Notes |
| --- | --- | --- |
| `schlage_ble.add_code` | `name`, `code`, optional `device_id` | Admin only. Proven: 6-digit codes at length 6, and a leading-zero code stored and later deleted by value. Keypad entry of that code was not tested. A 4-digit code was refused at length 6 before anything was sent. |
| `schlage_ble.delete_code` | `code`, optional `device_id` | Admin only. Proven: deletes by code value, including the leading-zero code. |
| `schlage_ble.get_code_length` | optional `device_id` | Admin only. Proven: returns the lock's code length. Length 0 was not tested. |
| `schlage_ble.set_code_length` | `length`, optional `device_id` | Admin only. Proven at lengths 4 and 6. **On the tested lock, writing the code length wiped every stored keypad code, including when the length written was the current one.** Lengths 5, 7, and 8 were not tested. |
| `schlage_ble.list_codes` | optional `device_id` | Admin only. Proven: returns stored code names, not the codes. |
| `schlage_ble.delete_all_codes` | `confirm`, optional `device_id` | Admin only. Proven: requires `confirm: true`; `confirm: false` was refused. Deletes every keypad code by rewriting the current length. The lock's own trait-4 attribute-2 delete-all was sent once and rejected with error 5. |
| `schlage_ble.repair_lock` | optional `programming_code`, `timeout`, `device_id` | Admin only. Proven on `3d0bf07`. Pass `programming_code` if the entry does not already store one. |

Keypad-code services accept optional `include_replies: true`. That diagnostic path was not part of the hardware proof.

`device_id` is only needed when more than one lock is configured. The expected code length (4 by default, 4 to 8) and the poll interval can be changed in the integration's options. Only lengths 4 and 6 were set on the tested lock.

Access codes go over Bluetooth using the lock's uWeave access-code trait. pyschlage itself does not offer access-code management over Bluetooth, so this uses its lower-level session. Treat it as experimental and check the keypad after a change.

## Lessons learned

- **Every pairing in testing followed a factory reset, and the reset wiped keypad codes each time.** Pairing without a reset was not tried. Re-add codes with `schlage_ble.add_code` afterwards.
- **After a factory reset, `lock_state` `UNKNOWN` was observed.** This happened after both resets. After the first, it changed to a real state once the bolt was moved at the door.
- **Start listening before you put the lock in pairing mode.** Use `repair_lock` or the setup screen's pair step first. In testing, pairing failed when Home Assistant was not already listening, and succeeded every time it was.
- **Restart after pairing was observed once.** A Home Assistant restart about a minute after pairing was followed by the lock dropping the pairing within a few minutes. Cause unconfirmed.
- **Slow battery swap was observed once.** After the batteries were out for a while, the lock stopped accepting the saved session and asked for a new cloud access token. Re-pairing locally (factory reset + pair) restored it. Cause unconfirmed; swapping batteries quickly may avoid it.
- **Setting the code length erases all keypad codes.** On the tested BE479, writing the keypad code length wiped every stored code, even when the length written was the one the lock already had. This was reproduced several times. `schlage_ble.delete_all_codes` uses this on purpose.
- **The lock's own delete-all command was rejected.** The trait-4 attribute-2 delete-all was sent once to the tested BE479 and rejected with error 5. What error 5 means is not documented.
- **Keypad programming after pairing.** Schlage and pyschlage documentation say keypad programming is disabled after pairing. That was not observed on the tested lock. Manage codes with the services.
- **HomeKit advertisements are separate.** The lock also sends Apple HomeKit "SENSE" advertisements from rotating addresses. Those are not the Allegion advertisement this integration uses. This integration only looks at advertisements with Allegion manufacturer data (Bluetooth company id 0x013B).

## Protocol notes and credits

- [dknowles2/pyschlage](https://github.com/dknowles2/pyschlage) provides the Bluetooth protocol implementation used here: the uWeave session, the GATT channel, and account-free commissioning (`pyschlage.ble.commission`) for the Sense BE479. Thank you to David Knowles and contributors.
- [huguesb/schlage-uweave](https://github.com/huguesb/schlage-uweave) documented the Schlage uWeave protocol and the local pairing exchange that pyschlage builds on.
- The lock speaks Google's uWeave protocol over BLE. Pairing uses the Programming Code to establish a local session key and then claims ownership, after which the lock issues the session tokens (SAT/CAT) that later connections use.

## License

MIT. See [LICENSE](LICENSE). Vendored pyschlage 2026.12.1 is Apache-2.0 licensed; see [`custom_components/schlage_ble/vendor/LICENSE`](custom_components/schlage_ble/vendor/LICENSE).
