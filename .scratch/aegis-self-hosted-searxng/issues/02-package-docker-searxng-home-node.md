# 02: Package self-hosted Docker SearXNG for Home Node (Linux Compose and Windows cmd launcher)

**What to build:** Package a self-hosted Docker SearXNG instance (`aegis-searxng`) with JSON API enabled for both **Home Node** Linux Compose deployments and the Windows `cmd` local launcher so **Assistant Core** has an always-ready private **Web Source** search backend on `127.0.0.1:8888` (Windows) or internal Docker networking `http://searxng:8080` (Linux) with zero manual setup.

**Blocked by:** 01 — Harden SearXNG JSON Web Source search client and default configuration in Assistant Core

**Status:** ready-for-agent

- [ ] **Home Node** ships a minimal SearXNG configuration enabling `html` and `json` search formats, disabling the external rate limiter for loopback/internal-only use, enabling curated Vietnamese and technical search engines (`google`, `bing`, `duckduckgo`, `wikipedia`, `github`), and sourcing the instance secret from `SEARXNG_SECRET` without hardcoding a static secret in the repository.
- [ ] **Home Node** Linux Compose adds an internal `searxng` service (not exposed to LAN) with healthcheck and restart policy, mounts the shipped SearXNG settings, and configures **Assistant Core** with `SEARXNG_BASE_URL=http://searxng:8080` and empty `WEB_SEARCH_HTML_URL`.
- [ ] The Windows `cmd` / PowerShell local launcher automatically creates and starts the `aegis-searxng` Docker container bound to `127.0.0.1:8888:8080` (generating a persistent or session secret if `SEARXNG_SECRET` is unset, supporting `-SkipSearxng`, verifying JSON search readiness, and stopping the container on `-StopDocker` / `stop-all`), and setup documentation is updated accordingly.
- [ ] Automated packaging and launcher tests validate the SearXNG configuration, Linux Compose wiring (`docker compose config`), environment templates, PowerShell 5.1 syntax, and `cmd` dry-run ordering without mutating live processes or PID files.
