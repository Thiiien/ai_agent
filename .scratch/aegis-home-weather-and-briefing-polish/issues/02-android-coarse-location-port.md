# 02: Android On-Demand Coarse Location Port (`ACCESS_COARSE_LOCATION`)

**What to build:** Allow the `Companion Device` to obtain the device's current approximate coordinates and human-readable locality name on demand using Android's standard coarse location permission and platform APIs—without adding Google Play Services dependencies, tracking location in the background, or leaking platform details into companion core or UI layers.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] Companion core defines a pure-Dart location port and immutable location result model capturing permission/service status (`ok`, `permission_denied`, `service_disabled`, `unavailable`), latitude, longitude, and optional resolved locality/city name.
- [ ] Native Android implementation declares `ACCESS_COARSE_LOCATION`, checks permission status without prompting automatically until explicitly requested, fetches a bounded coarse location fix (using fresh last-known location or a single timeout-bounded update via Android `LocationManager`), resolves a readable city/locality name via Android `Geocoder` with safe fallback, and releases all location callbacks immediately on completion, timeout, or teardown.
- [ ] Denied permission, disabled device location services, or geocoder failure degrade cleanly into structured status results with zero crashes.
- [ ] In-memory test adapter and iOS platform stub preserve all companion architecture boundaries (pure Dart core, UI decoupled from platform adapters).
- [ ] Automated Flutter unit/contract tests and Android Gradle unit/compile verification pass cleanly.
