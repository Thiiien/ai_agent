# 01: Persistent Ollama RAM keep-alive and 4-core CPU tuning for Home Node

**What to build:** Eliminate recurring ~10-second cold model-reload delays on CPU-only **Home Node** hosts by configuring **Assistant Core** and **Home Node** packaging to keep the active local LLM resident in RAM (`keep_alive = "-1"` by default, configurable via environment settings), pre-warming the active model on startup and after **Owner Console** model switches, and documenting/shipping CPU-tuned Ollama server and Modelfile defaults (`num_thread 4`, `num_ctx 3072`, Flash Attention, parallel slots) for 4-core physical CPUs.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** exposes a configurable `LOCAL_LLM_KEEP_ALIVE` setting defaulting to `"-1"` (keep resident in RAM indefinitely, accepting standard Ollama duration strings like `"30m"` or `"-1"`) and uses it during startup model warm-up and after **Owner Console** active-model updates.
- [x] **Home Node** deployment configuration (Linux Compose `ollama` service, example environment templates, and Windows/Linux setup guide) configures `OLLAMA_KEEP_ALIVE=-1`, `OLLAMA_FLASH_ATTENTION=1`, and `OLLAMA_NUM_PARALLEL=2`, and documents creating/tuning the `ai-agent-llm` Modelfile with `num_thread 4` and `num_ctx 3072` for 4-core CPU-only PCs.
- [x] Automated tests verify that warm-up requests pass the configured `keep_alive` value (defaulting to `"-1"`), reject invalid/blank values safely, and validate the updated **Home Node** Compose `ollama` environment wiring.

## Comments

- Implemented in `511bc09` and refined after dual-axis Standards + Spec code review in `f4dbbc8`:
  - `Settings.local_llm_keep_alive` (`LOCAL_LLM_KEEP_ALIVE`, default `"-1"`) validated via `validate_ollama_keep_alive()` (accepting `"-1"`, `"0"`, and standard Go/Ollama durations including fractional and negative unit-qualified strings; rejecting blank/control/invalid values).
  - `warmup_ollama_models()` serializes `"-1"` / `"0"` as JSON integers `-1` / `0` for Ollama's `/api/generate` and `/api/embed` API (preventing HTTP 400 from `time.ParseDuration`), logs a concise warning on HTTP >= 400, and tracks/cancels superseded `app.state.warmup_task` runs across startup and `POST /api/v1/owner/models/select`.
  - Updated `Modelfile.ai-agent` (`num_thread 4`, `num_ctx 3072`), `deploy/home-node/docker-compose.yml`, `deploy/home-node/.env.home-node.example`, `.env.example`, and `docs/HOME_NODE_GUIDE.md`.
- Verified:
  - `docker compose --env-file deploy/home-node/.env.home-node.example -f deploy/home-node/docker-compose.yml --profile local-llm config -q` -> exit `0`.
  - Full offline `pytest -q` -> `224 passed, 2 deselected, 0 failed`.
