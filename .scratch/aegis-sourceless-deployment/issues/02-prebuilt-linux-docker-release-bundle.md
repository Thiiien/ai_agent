# 02: Prebuilt Docker image deployment and offline Linux Home Node release bundle

**What to build:** Enable **Home Node** Linux appliance hosts to deploy and upgrade **Assistant Core**, **Device Bridge**, and **Voice Station** from prebuilt versioned container images (via GHCR or an offline `.tar` archive) using only a minimal configuration bundle with zero source code or Git required on the target machine, while keeping local developer builds supported.

**Blocked by:** 01 — Make Assistant Core runtime assets wheel-safe and add Docker build ignore rules

**Status:** ready-for-agent

- [ ] **Home Node** Linux Compose services for **Assistant Core**, **Home Assistant** **Device Bridge**, and **Voice Station** reference configurable prebuilt container images (registry and tag) cleanly while preserving local image build support for developers.
- [ ] A local release packager produces a self-contained Linux deployment bundle containing only runtime deployment configuration (Compose manifests, audio overlay, sanitized environment template, SearXNG config, Ollama Modelfile, `systemd` unit, and deployment README) with zero Python source trees, Git files, runtime data, or real secrets, and supports an optional offline container image archive export.
- [ ] Automated tests validate Compose rendering with both default and overridden registry/tag settings, verify the generated Linux release bundle contains all required deployment files and excludes source code and secrets, and verify Compose validation succeeds directly inside the unpacked bundle directory without the parent repository.
