# 01: Backend Local Weather Gateway (Open-Meteo + 15-Minute Cache) & Glossary Update

**What to build:** Give authenticated `User`s fast, free, read-only local weather data from `Assistant Core` so the `Companion Device` Home screen can display current outdoor conditions without needing an API key, Home Assistant dependency, or extra network wait on repeated refreshes. `Assistant Core` queries Open-Meteo for the supplied coordinates, maps WMO weather codes into Vietnamese condition labels and semantic icon keys, caches responses for 15 minutes keyed by rounded coordinates (~1 km precision), keeps read-only display weather completely outside LLM `Taint Lock`, and degrades cleanly if upstream internet is unavailable. Update the `Home Briefing` glossary entry accordingly.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] `Assistant Core` exposes an authenticated read-only weather endpoint validating latitude (`-90..90`) and longitude (`-180..180`) and optional display location label, returning temperature (`°C`), apparent/feels-like temperature (`°C`), relative humidity (`%`), wind speed (`km/h`), surface pressure (`hPa`), daytime flag, Vietnamese condition label, semantic icon key, location label, and update timestamp.
- [ ] Responses are cached in memory for 15 minutes keyed by rounded coordinates (~2 decimal places / ~1 km) so repeated Home refreshes incur zero upstream latency, with clean stale/unavailable error responses (never crashing or mutating `Session` / `Taint Lock` state).
- [ ] Unauthenticated requests are rejected with HTTP 401 and invalid coordinates are rejected with HTTP 422.
- [ ] Domain glossary updates `Home Briefing` to acknowledge read-only outdoor weather context without implying background push scheduling.
- [ ] Automated backend tests cover valid Open-Meteo responses, WMO code Vietnamese/icon mapping, 15-minute coordinate cache hit/expiry, coordinate validation, auth enforcement, and upstream timeout/error degradation.
