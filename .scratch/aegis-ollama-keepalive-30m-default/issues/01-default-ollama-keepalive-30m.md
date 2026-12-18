# 01: Default Ollama keep-alive to 30m across Assistant Core, Home Node packaging, and documentation

**What to build:** Set the default local LLM keep-alive policy across **Assistant Core** and **Home Node** deployment configuration to `"30m"` instead of `"-1"` so local models stay warm across active sessions while automatically releasing RAM after 30 minutes of idle time, while preserving full configurability for `"-1"`, `"0"`, and any valid Ollama duration string.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** defaults `LOCAL_LLM_KEEP_ALIVE` to `"30m"` and sends `"30m"` during startup model warm-up and after **Owner Console** active-model switches when no override is configured, while still accepting and properly serializing overrides such as `"-1"`, `"0"`, and standard Ollama duration strings.
- [x] **Home Node** deployment configuration (Compose `ollama` and `assistant-core` services, environment templates, and setup documentation) defaults `OLLAMA_KEEP_ALIVE` and `LOCAL_LLM_KEEP_ALIVE` to `"30m"` (noting `"-1"` as an optional override for dedicated high-RAM hosts).
- [x] Automated tests verify the `"30m"` default end-to-end across **Assistant Core** warm-up, **Owner Console** model switches, and **Home Node** packaging validation, while retaining coverage for `"-1"`/`"0"` integer serialization and invalid-value rejection.

## Comments

- Implemented in `ca485b6` and tightened doc override assertion after dual-axis Standards + Spec code review in `bd2f742`.
- Verified:
  - `docker compose --env-file deploy/home-node/.env.home-node.example -f deploy/home-node/docker-compose.yml --profile local-llm config -q` -> exit `0` (and default interpolation without `--env-file` resolves to `30m`).
  - Full offline `pytest -q` -> `224 passed, 2 deselected, 0 failed`; targeted re-verification after review fix -> `22 passed`.
