# 01: Remove Demo Devices, Domain Docs & Bridge Onboarding Protocol / Assistant Core Gateway

**What to build:** Clean all virtual demo devices out of the local Home Assistant test instance so only real devices exist, establish canonical domain documentation for `Device Onboarding` (including how future custom Wi-Fi and Bluetooth `Device Bridge` modules plug in without modifying Home Assistant, `Assistant Core`, or the mobile app), and extend the Open Device Bridge Protocol SDK and `Assistant Core` with an Owner-only `Device Onboarding` gateway supporting multi-bridge discovery matching (`discovery_hints` for Wi-Fi mDNS/SSDP and Bluetooth LE).

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] The virtual demo integration is removed from the local Docker Home Assistant environment and re-synced with `Assistant Core`, leaving zero virtual demo `Connected Device` entries.
- [ ] Domain glossary defines `Device Onboarding` (aligned with `Device Bridge`, `Connected Device`, `Owner`, `Access Policy`, and `Receipt`) and a new Architecture Decision Record documents Companion-assisted Wi-Fi/BLE discovery, bridge-delegated onboarding, and how to extend with custom Wi-Fi/BLE `Device Bridge` services without forking Home Assistant.
- [ ] The `Device Bridge` SDK supports declaring onboarding support, advertising `discovery_hints` (Wi-Fi mDNS/SSDP and BLE Service UUID / name prefixes), listing available onboarding options/discoveries, and starting, advancing, and canceling multi-step onboarding flows.
- [ ] `Assistant Core` exposes Owner-only `Device Onboarding` endpoints (list onboarding-capable bridges & options, match scanned Wi-Fi/BLE candidates across registered bridges via `discovery_hints`, start/submit/cancel onboarding steps), rejects non-Owner callers with HTTP 403, records immutable `Receipt` audit entries for onboarding actions and denials, and automatically re-syncs the target bridge and grants `Owner` access when an onboarding flow creates a new entry.
- [ ] Connected-device listing indicates whether the authenticated actor is allowed to onboard new devices so the `Companion Device` UI hides onboarding actions from non-Owner `User`s without an extra round-trip.
- [ ] Automated backend and SDK tests verify Owner-only enforcement, multi-bridge discovery matching (including custom BLE/Wi-Fi bridges), step-by-step onboarding flow completion with auto-sync, cancellation, and `Receipt` audit integrity.
