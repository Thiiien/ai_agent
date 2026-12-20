# 01: Make Assistant Core runtime assets wheel-safe and add Docker build ignore rules

**What to build:** Ensure **Assistant Core** resolves its **Owner Console** static assets and **Assistant** prompt templates reliably even when installed from a compiled Python wheel outside a source repository checkout, and add repository Docker ignore rules so container builds exclude local virtual environments, runtime data, secret environment files, Git history, and mobile app build trees.

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] **Assistant Core** locates its **Owner Console** UI assets and **Assistant** prompt templates cleanly both from a developer source checkout and when installed into an isolated Python environment where assets live in the working directory or a configured runtime directory.
- [ ] Docker build ignore rules at repository root exclude local virtual environments, runtime databases and models, secret `.env` files, Git metadata, scratch notes, tests, and the **Companion Device** mobile project while preserving everything required to build the **Home Node** container images.
- [ ] Automated tests verify **Owner Console** UI resolution and **Assistant** prompt loading outside a source checkout as well as the Docker ignore coverage against sensitive/bloat paths.
