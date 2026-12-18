# 01: Persistent Ollama RAM keep-alive and 4-core CPU tuning for Home Node

**What to build:** Eliminate recurring ~10-second cold model-reload delays on CPU-only **Home Node** hosts by configuring **Assistant Core** and **Home Node** packaging to keep the active local LLM resident in RAM (`keep_alive = "-1"` by default, configurable via environment settings), pre-warming the active model on startup and after **Owner Console** model switches, and documenting/shipping CPU-tuned Ollama server and Modelfile defaults (`num_thread 4`, `num_ctx 3072`, Flash Attention, parallel slots) for 4-core physical CPUs.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] **Assistant Core** exposes a configurable `LOCAL_LLM_KEEP_ALIVE` setting defaulting to `"-1"` (keep resident in RAM indefinitely, accepting standard Ollama duration strings like `"30m"` or `"-1"`) and uses it during startup model warm-up and after **Owner Console** active-model updates.
- [ ] **Home Node** deployment configuration (Linux Compose `ollama` service, example environment templates, and Windows/Linux setup guide) configures `OLLAMA_KEEP_ALIVE=-1`, `OLLAMA_FLASH_ATTENTION=1`, and `OLLAMA_NUM_PARALLEL=2`, and documents creating/tuning the `ai-agent-llm` Modelfile with `num_thread 4` and `num_ctx 3072` for 4-core CPU-only PCs.
- [ ] Automated tests verify that warm-up requests pass the configured `keep_alive` value (defaulting to `"-1"`), reject invalid/blank values safely, and validate the updated **Home Node** Compose `ollama` environment wiring.
