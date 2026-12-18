# 01: Default Ollama keep-alive to 30m across Assistant Core, Home Node packaging, and documentation

**What to build:** Set the default local LLM keep-alive policy across **Assistant Core** and **Home Node** deployment configuration to `"30m"` instead of `"-1"` so local models stay warm across active sessions while automatically releasing RAM after 30 minutes of idle time, while preserving full configurability for `"-1"`, `"0"`, and any valid Ollama duration string.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] **Assistant Core** defaults `LOCAL_LLM_KEEP_ALIVE` to `"30m"` and sends `"30m"` during startup model warm-up and after **Owner Console** active-model switches when no override is configured, while still accepting and properly serializing overrides such as `"-1"`, `"0"`, and standard Ollama duration strings.
- [ ] **Home Node** deployment configuration (Compose `ollama` and `assistant-core` services, environment templates, and setup documentation) defaults `OLLAMA_KEEP_ALIVE` and `LOCAL_LLM_KEEP_ALIVE` to `"30m"` (noting `"-1"` as an optional override for dedicated high-RAM hosts).
- [ ] Automated tests verify the `"30m"` default end-to-end across **Assistant Core** warm-up, **Owner Console** model switches, and **Home Node** packaging validation, while retaining coverage for `"-1"`/`"0"` integer serialization and invalid-value rejection.
