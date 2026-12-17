# 03: Home Weather Hero Card, Streamlined `Home Briefing` & Release AOT Verification

**What to build:** Display live local weather prominently on the Home screen and declutter `Home Briefing` so the Home screen feels calm, scannable, and faithful to the target Bento layout. Directly below the greeting header, show a dedicated Weather Hero Card powered by the device's coarse location and `Assistant Core`'s weather gateway (with an inline one-tap permission prompt when location permission has not yet been granted, never blocking workspace refresh or triggering offline banners). Streamline `Home Briefing` by removing the `Chờ duyệt`, `Thiết bị bật`, and `Phiên chat` metric tiles while keeping the priority reminder banner (which continues to surface pending `Approval Request`s, due `Task`s, upcoming calendar events, and bridge alerts) alongside `Task hôm nay` and, when available, indoor `Nhiệt độ phòng` (from a real temperature `Connected Device`) or active `Cảnh báo`.

**Blocked by:** 01: Backend Local Weather Gateway (Open-Meteo + 15-Minute Cache) & Glossary Update; 02: Android On-Demand Coarse Location Port (`ACCESS_COARSE_LOCATION`).

**Status:** resolved

- [x] Companion transport and controller fetch weather asynchronously using the location port when location permission is granted, provide an explicit action to request location permission and load weather when not yet granted, and gracefully tolerate weather/location unavailability without blocking `refreshWorkspace()` or marking `Assistant Core` offline.
- [x] The Home screen renders a dedicated Weather Hero Card directly below the greeting header using Midnight Slate Dark + Light Mode semantic tokens: vector Material weather icon (zero emoji), Vietnamese condition label, resolved location name, large temperature display, and 4 compact sub-metrics (`Cảm nhận`, `Độ ẩm`, `Gió`, `Áp suất`), plus a compact one-tap prompt when location permission is needed.
- [x] `Home Briefing` removes the `Chờ duyệt`, `Thiết bị bật`, and `Phiên chat` metric tiles while preserving the priority reminder action tile (including pending `Approval Request` routing), `Task hôm nay`, and real indoor `Nhiệt độ phòng` (when a temperature sensor `Connected Device` exists) or active `Cảnh báo` (when bridge alerts are present).
- [x] All Flutter widget/unit tests, architecture boundary tests, and static analysis pass cleanly.
- [x] Local `Assistant Core` is restarted with the weather gateway, a Release AOT APK is built and installed on the connected Android device, and live weather + Home layout are verified with zero crashes.
