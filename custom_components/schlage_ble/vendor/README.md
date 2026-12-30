# Vendored pyschlage 2026.12.1

This directory contains an unmodified copy of [pyschlage](https://github.com/dknowles2/pyschlage) 2026.12.1, including the `ble` extra modules.

Home Assistant currently pins an older `pyschlage` release for the official Schlage cloud integration. Those 2026.11.x releases do not include Bluetooth LE support. This integration needs 2026.12.1, which first added `Lock.lock_state` on top of the BLE extra introduced in 2026.12.0.

Vendoring keeps this integration from upgrading or replacing the `pyschlage` copy used by Home Assistant core. The Apache-2.0 license is in [LICENSE](LICENSE).
