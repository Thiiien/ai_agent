# 01: Harden SearXNG JSON Web Source search client and default configuration in Assistant Core

**What to build:** Make self-hosted SearXNG JSON the primary **Web Source** search backend for **Assistant Core** instead of DuckDuckGo HTML scraping, bypassing system HTTP proxy settings for loopback/local SearXNG endpoints, failing fast with a clear actionable error whenever `SEARXNG_BASE_URL` is configured and SearXNG is unreachable or returns an HTTP error (never silently falling back to DuckDuckGo HTML), and preserving **Taint Lock**, domain allowlist filtering, and **Owner Console** engine visibility.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] When `SEARXNG_BASE_URL` is configured, **Assistant Core** queries `<SEARXNG_BASE_URL>/search?format=json` with loopback/local HTTP proxy bypass (`trust_env=False` for local hosts), filters returned results to HTTPS URLs honoring `allowed_web_domains`, and keeps **Taint Lock** and **Receipt** enforcement intact.
- [ ] When `SEARXNG_BASE_URL` is configured and SearXNG is unreachable, times out, returns HTTP 4xx/5xx, or returns malformed JSON, **Assistant Core** fails fast with a clear error referencing SearXNG and never silently falls back to DuckDuckGo HTML scraping.
- [ ] Default environment configuration templates point `SEARXNG_BASE_URL` to the self-hosted local SearXNG endpoint (`http://127.0.0.1:8888` on Windows local setups) with `WEB_SEARCH_HTML_URL` cleared by default, while still allowing legacy HTML search overrides when explicitly configured.
- [ ] Automated tests verify SearXNG JSON search results, domain allowlist enforcement, loopback proxy bypass, fail-fast error handling without DuckDuckGo fallback, and **Owner Console** SearXNG policy reporting.
