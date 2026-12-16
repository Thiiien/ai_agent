# 04: Companion "Scan & Add Device" Discovery & Dynamic Onboarding UI

**What to build:** Enable the `Owner` to discover and add real devices directly from the `Companion Device` app using a bridge-agnostic "Quét & Thêm thiết bị" experience that combines on-demand Wi-Fi & Bluetooth LE scanning with multi-step bridge-delegated onboarding forms and immediate Home Bento refresh.

**Blocked by:** 01: Remove Demo Devices, Domain Docs & Bridge Onboarding Protocol / Assistant Core Gateway; 02: Home Assistant Bridge Config Flow Onboarding & Live Docker Verification; 03: Android On-Demand Wi-Fi (mDNS/SSDP) & Bluetooth LE Nearby Device Scanner.

**Status:** ready-for-agent

- [ ] Only an `Owner` with at least one onboarding-capable `Device Bridge` sees the "+ Thêm thiết bị" entry point on Home (including the empty-devices state) and on the Profile & Devices screen; non-Owner `User`s never see it.
- [ ] Opening "Quét & Thêm thiết bị" automatically starts an 8–10 second Wi-Fi + Bluetooth LE scan (with live progress, a "Quét lại" button, and immediate scan stop on close) while also loading bridge-discovered items and a searchable manual integration list.
- [ ] Scanned Wi-Fi and BLE candidates are matched through `Assistant Core` against registered `Device Bridge` discovery hints: matched candidates show an actionable "Kết nối" button (supporting both Home Assistant and future custom Wi-Fi/BLE bridges), while unmatched BLE devices show signal strength, detected protocol hint, and a clear status note explaining that a Bluetooth-capable bridge host / ESPHome Bluetooth Proxy or Wi-Fi setup is required.
- [ ] Tapping "Kết nối" or choosing a manual integration launches a dynamic multi-step onboarding sheet inside the app (text/password/integer/boolean/select fields, menu choices, external-OAuth guidance, inline validation errors, cancel handling), and completing onboarding refreshes `Connected Device` inventory so newly added devices appear immediately on Home Bento.
- [ ] The UI remains completely bridge-agnostic (preserving all architecture boundary tests with zero hardcoded bridge vendor strings), passes full widget/unit tests and static analysis, and is verified on a freshly built Release AOT APK installed on the connected Android device.
