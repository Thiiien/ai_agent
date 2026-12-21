# 02: One-command Windows production deployer bundled in Windows Home Node release archive

**What to build:** Ship a single, idempotent Windows deployment entry point at the root of the unpacked sourceless Windows **Home Node** release archive so an operator on a fresh Windows PC can unpack the archive and run one `cmd` command to verify prerequisites, generate missing secrets safely for **Assistant Core** and **Home Assistant** **Device Bridge**, capture the **Home Assistant** access token once, provision offline Vietnamese speech models, install the bundled wheel with voice extras, start and health-check the full stack (reusing the existing local launcher without duplicating daemon orchestration), and perform clean upgrades or dry-runs.

**Blocked by:** 01 — One-command Linux production deployer bundled in Linux Home Node release archive

**Status:** resolved

- [x] The Windows **Home Node** release archive includes a root `deploy.cmd` entry point (reusing the existing local launcher) supporting fresh deploy, `upgrade`, `dry-run`, `-SkipVoiceModels`, `-NonInteractive`, `stop`, and `stop-all`.
- [x] The Windows deployer checks prerequisites (Python 3.13, Ollama, Docker Desktop), idempotently initializes `.env` and `.env.ha.local` with matching randomly generated secrets (preserving existing values and runtime data on re-run or `upgrade`), starts **Home Assistant** first for a one-time `HA_ACCESS_TOKEN` prompt (skipping when already set or in dry-run/non-interactive mode), copies offline sibling `voice_models` or downloads Vietnamese Sherpa-ONNX, Silero VAD, and Piper models into the local voice models directory, installs the bundled wheel with voice extras, starts all services, and reports **Owner Console** readiness.
- [x] Deployment documentation and automated tests verify `deploy.cmd` inclusion at the root of the Windows release archive (with zero source trees or real secrets), PowerShell 5.1 syntax validity, secret-generation and upgrade idempotency, and clean `deploy.cmd dry-run` execution directly inside an unpacked sourceless bundle directory outside the repository.

## Comments

- Implemented in `a94945f` and hardened after dual-axis Standards + Spec review in `b98c236` (`filter='data'` tar-slip protection, atomic `.env`/`.env.ha.local` replacement, `-OnlyHomeAssistant` reuse in `run_local.ps1`, `-BootstrapPython` handoff for `py -3.13`, dot-sourceable tests without test-only CLI switches).
- Verified: PowerShell 5.1 AST syntax check on `scripts/run_local.ps1` and `scripts/deploy_windows.ps1` (`0` errors); unpacked Windows `.zip` `deploy.cmd dry-run` & `upgrade -DryRun` without `-PythonExe`; full offline `pytest -q` -> `250 passed, 2 deselected, 0 failed`.
