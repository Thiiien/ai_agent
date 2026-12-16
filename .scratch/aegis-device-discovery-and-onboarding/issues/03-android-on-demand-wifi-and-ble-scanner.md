# 03: Android On-Demand Wi-Fi (mDNS/SSDP) & Bluetooth LE Nearby Device Scanner

**What to build:** Give the `Companion Device` an on-demand, battery-safe local scanner that discovers nearby Wi-Fi LAN and Bluetooth LE devices around the phone and delivers normalized discovery candidates to the companion core without leaking platform details into UI layers.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] Companion core defines a platform-independent nearby-device discovery port and normalized candidate model capturing transport (`wifi` or `bluetooth`), display name, stable identifier, IP/host and port (for Wi-Fi), mDNS/SSDP service type, Bluetooth RSSI, advertised BLE Service UUIDs, manufacturer/protocol hint (such as BTHome, SwitchBot, Matter-BLE, Govee, or Generic BLE), and deduped updates.
- [ ] Android native implementation scans Wi-Fi LAN devices using `NsdManager` (mDNS for common smart-device service types) plus bounded UDP SSDP/UPnP discovery, and scans nearby Bluetooth LE advertisements using `BluetoothLeScanner`.
- [ ] Required runtime permissions (nearby Wi-Fi and Android 12+ Bluetooth scan/connect permissions) are requested only on demand when scanning starts—never at app boot—and partial permission grants or disabled Wi-Fi/Bluetooth degrade transparently with clear per-radio status instead of crashing.
- [ ] Each scan runs as a bounded 8–10 second burst and releases all Android NSD/socket/BLE scan callbacks immediately on stop, cancellation, or lifecycle teardown so zero background scanning drains battery.
- [ ] In-memory test adapters and non-Android stubs preserve all companion architecture boundaries, and automated tests cover deduplication, bounded scan lifecycle, partial radio availability, permission denial handling, and BLE protocol classification.
