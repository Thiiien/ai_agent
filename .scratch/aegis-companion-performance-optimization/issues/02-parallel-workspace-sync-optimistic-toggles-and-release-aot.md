# 02: Parallel Workspace Sync, Persistent HTTP Transport, Optimistic Device Toggles & Release AOT Verification

**What to build:** Cut workspace refresh latency and make device switches feel instant while verifying real-device frame smoothness on an AOT release build. Workspace refresh loads sessions, `Task` items, `Connected Device` inventory, bridge alerts, and pending `Approval Request` items in parallel without blocking on the slow model-probing health endpoint, while still detecting and surfacing the transparent offline banner when Assistant Core is unreachable. HTTP calls reuse a persistent keep-alive client instead of opening a fresh client per request. Realtime heartbeat `pong` frames update internal liveness timestamps silently without triggering UI rebuilds. Toggling a `LOW` or `MEDIUM` risk `Connected Device` flips state optimistically right away and rolls back automatically if the server rejects the command, fails offline, or returns a pending approval; `HIGH` risk devices never apply optimistic state changes and always preserve the biometric approval flow. Finally, after integrating with Ticket 01, build and install a Release AOT APK on the connected Android test device and verify reduced frame jank against the captured baseline.

**Blocked by:** None (can start immediately; final combined Release AOT device verification runs after integrating Ticket 01 and Ticket 02).

**Status:** ready-for-agent

- [ ] Workspace refresh fetches sessions, `Task` items, `Connected Device` items, alerts, and pending `Approval Request` items concurrently without waiting on the slow health probe first, and accurately toggles offline/online banner state on connection loss and recovery.
- [ ] HTTP JSON requests reuse a shared persistent client (with clean lifecycle disposal) instead of constructing a new client per request.
- [ ] Incoming realtime `pong` heartbeat frames update internal heartbeat state without notifying UI listeners.
- [ ] Toggling a `LOW` or `MEDIUM` risk `Connected Device` updates its visible state immediately and cleanly reverts to the prior state on error, offline failure, or unexpected pending approval; `HIGH` risk devices never mutate state optimistically.
- [ ] Automated unit and widget tests cover concurrent refresh, offline detection, silent `pong` handling, persistent HTTP client reuse, and optimistic toggle success/rollback/HIGH-risk exclusion.
- [ ] Release AOT APK builds cleanly, installs on the connected Android test device, and `dumpsys gfxinfo` confirms dramatically lower UI-thread frame times and jank compared to the baseline.
