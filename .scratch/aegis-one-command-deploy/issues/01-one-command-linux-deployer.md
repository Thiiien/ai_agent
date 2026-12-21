# 01: One-command Linux production deployer bundled in Linux Home Node release archive

**What to build:** Ship a single, idempotent Linux deployment script directly inside the sourceless Linux **Home Node** release archive so an operator on a fresh Ubuntu or Debian host can unpack the archive and run one command to install prerequisites, generate secrets safely, load offline container images or pull from GHCR, capture the **Home Assistant** access token once, provision local Ollama models and offline Vietnamese speech models, install matching `systemd` power-loss recovery, optionally configure safe LAN-only firewall rules, and verify full stack health — as well as cleanly run upgrades and dry-runs.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] The Linux **Home Node** release archive includes an executable `deploy.sh` script supporting fresh install, `--upgrade`, `--dry-run`, `--audio` / `--headless` (with automatic `/dev/snd` detection), `--host-ollama` (defaulting to Docker Ollama via `--profile local-llm`), `--skip-voice-models`, and opt-in `--configure-ufw`.
- [x] On fresh install, `deploy.sh` checks/installs Docker Engine and Compose v2, initializes `.env.home-node` with owner-only permissions (`0600`) and randomly generated secrets (preserving existing secrets and volumes on re-run or `--upgrade`), loads a sibling offline image `.tar` archive when present or pulls from GHCR otherwise, starts **Home Assistant** first and pauses once for `HA_ACCESS_TOKEN` (skipping when already populated), provisions `qwen2.5:3b`, `bge-m3`, and `ai-agent-llm`, copies offline `voice_models` when present or downloads Vietnamese Sherpa-ONNX, Silero VAD, and Piper models into the voice volume, installs a matching `systemd` service unit, and verifies container health.
- [x] When `--configure-ufw` is passed, `deploy.sh` preserves SSH access before enabling UFW and restricts **Assistant Core** and **Home Assistant** access to LAN ranges without exposing internal **Device Bridge**, Ollama, or SearXNG ports.
- [x] Deployment documentation and automated tests verify `deploy.sh` inclusion in the Linux release archive (without breaking sourceless or secret-free invariants), shell syntax validity, and `--dry-run` behavior without mutating the host.

## Comments

- Implemented in `66800ad` and hardened after dual-axis Standards + Spec review in `b98c236` (`umask 077` secret temp writes, `DOCKER-USER` LAN-only rules in `/etc/ufw/after.rules`, real `docker inspect` health verification, active `systemd` restart on `--upgrade`, and Git Bash execution tests for `step_init_env`, `upsert_env_value`, and `install_ufw_docker_lan_rules`).
- Verified: `bash -n` exit `0`, LF-only & `100755` mode, `docker compose config -q` exit `0`, full offline `pytest -q` -> `250 passed, 2 deselected, 0 failed`.
