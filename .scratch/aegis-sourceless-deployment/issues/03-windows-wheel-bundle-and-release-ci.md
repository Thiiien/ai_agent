# 03: Sourceless Windows Wheel release bundle and GitHub Actions release pipeline

**What to build:** Enable deploying the full **Home Node** stack on a Windows PC without cloning the source repository by shipping a self-contained Windows release `.zip` bundle (containing a compiled Python wheel, **Owner Console** UI assets, prompts, Windows `cmd` launcher, Ollama Modelfile, and SearXNG config), upgrading the Windows launcher setup mode to install from the bundled wheel automatically, and automating both Linux GHCR image publishing and Linux/Windows release bundle uploads via GitHub Actions.

**Blocked by:** 01 — Make Assistant Core runtime assets wheel-safe and add Docker build ignore rules, 02 — Prebuilt Docker image deployment and offline Linux Home Node release bundle

**Status:** resolved

- [x] The local release packager builds a Windows release `.zip` bundle containing the compiled Python wheel, **Owner Console** static assets, **Assistant** prompt templates, Windows `cmd` and PowerShell launcher scripts, sanitized environment template, Ollama Modelfile, and SearXNG settings — with zero source repository directories, Git metadata, runtime data, or real secrets.
- [x] The Windows launcher setup mode automatically detects an unpacked release bundle (bundled wheel present, no editable source project) and installs the package with voice extras from the wheel while keeping editable install behavior in developer source checkouts.
- [x] A GitHub Actions release workflow (triggered on `v*` version tags and manual dispatch) builds and pushes the **Home Node** runtime and **Voice Station** container images to GHCR, builds the sourceless Linux and Windows `.zip` bundles, and attaches them to a GitHub Release; deployment guides document both online and offline sourceless workflows.
- [x] Automated tests verify the Windows `.zip` bundle contents (and absence of source/secrets), verify the GitHub Actions workflow structure and triggers, and verify the Windows launcher runs `dry-run` and `setup -DryRun` cleanly from an unpacked sourceless bundle directory outside the repository.

## Comments

- Implemented in `e364e3e` and refined after dual-axis Standards + Spec review in `9ce39f5` (unpacked Windows bundle `dry-run` / `setup -DryRun` succeeds cleanly without `-PythonExe` when `.venv` does not exist yet, manual `workflow_dispatch` also publishes GitHub Releases with explicit `tag_name`, and workflow reuses `scripts.build_release` version helpers).
- Verified: full offline `pytest -q` -> `246 passed, 2 deselected, 0 failed`.
