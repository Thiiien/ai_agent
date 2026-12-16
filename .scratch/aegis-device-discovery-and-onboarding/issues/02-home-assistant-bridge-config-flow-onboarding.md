# 02: Home Assistant Bridge Config Flow Onboarding & Live Docker Verification

**What to build:** Implement `Device Onboarding` inside the Home Assistant `Device Bridge` by wrapping Home Assistant's Config Flow API so the `Owner` can connect real Wi-Fi LAN devices and integrations directly from `Assistant Core` without visiting Home Assistant's web UI.

**Blocked by:** 01: Remove Demo Devices, Domain Docs & Bridge Onboarding Protocol / Assistant Core Gateway.

**Status:** ready-for-agent

- [ ] The Home Assistant `Device Bridge` registers onboarding support and declares accurate Wi-Fi `discovery_hints` (covering standard LAN services such as Cast, Hue, ESPHome, Shelly, WLED, HomeKit IP, Matter IP, and UPnP/DLNA) so scanned Wi-Fi candidates match the right integration handler automatically.
- [ ] Listing onboarding options returns both Home Assistant's own auto-discovered flows and a clean catalog of supported/searchable integrations for manual setup (including cloud-backed Wi-Fi ecosystems).
- [ ] Starting an onboarding flow maps Wi-Fi discovery hints (host/IP, port, name, or existing discovered flow) into the Home Assistant Config Flow and returns normalized step schemas (form fields with labels/types/required flags/defaults, menu choices, external-OAuth browser instructions, completion summary, or abort reason).
- [ ] Submitting step data advances the Home Assistant Config Flow cleanly, surfaces field-level and base validation errors clearly, supports canceling in-progress flows, and ensures newly added entities appear immediately on the subsequent bridge sync into `Assistant Core`.
- [ ] Automated bridge tests cover option listing, discovery-hint matching, multi-step form/menu/external-step/abort flows, validation errors, and cancellation, and live verification confirms clean Config Flow interaction against the cleaned Docker Home Assistant instance.
