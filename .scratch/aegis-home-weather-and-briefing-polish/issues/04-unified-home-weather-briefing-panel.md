# 04: Unified Home Weather & `Home Briefing` Panel

**What to build:** Combine the separate Weather panel and `Home Briefing` panel on the Home screen into a single cohesive hero panel directly below the greeting header so vertical space is used efficiently and devices (or onboarding CTAs) sit higher above the fold. Inside the unified panel, the top section shows current outdoor weather (Material vector icon, Vietnamese condition label, location name, large temperature, refresh control, and 4 compact sub-metrics: `Cảm nhận`, `Độ ẩm`, `Gió`, `Áp suất`), or an inline compact one-tap location permission/retry strip when coarse location is denied or disabled, or collapses away seamlessly when unavailable. A subtle divider separates the visible weather section from the assistant briefing block below (priority reminder action tile for pending `Approval Request`s, due `Task`s, upcoming calendar events, or bridge alerts, plus `Task hôm nay` and optional real indoor `Nhiệt độ phòng` or active `Cảnh báo`).

**Blocked by:** None (Tickets 01–03 are resolved; can start immediately).

**Status:** ready-for-agent

- [ ] The Home screen renders a single unified hero panel combining weather and `Home Briefing` instead of two stacked bordered cards, preserving Midnight Slate Dark + Light Mode semantic tokens and zero emojis.
- [ ] When weather data is loaded, the weather block (icon, condition, location, temperature, refresh button, and 4 sub-metrics) sits cleanly inside the top of the unified panel above a subtle divider separating it from the priority reminder and task/indoor metrics.
- [ ] When location permission is denied or location services are disabled, a compact inline one-tap CTA (`Bật vị trí` / `Thử lại`, >= 48dp touch target) renders inside the top of the unified panel without creating a second separate card; when location/weather is unavailable, the weather block and divider collapse cleanly with no awkward empty gap.
- [ ] Layout stays overflow-free on small phones at 1.4x Dynamic Type (360x740), preserves all architecture boundaries, and passes updated Flutter widget tests and static analysis.
- [ ] A fresh Release AOT APK builds cleanly and installs on the connected Android device with zero crashes.
