# 01: Virtualized Home Bento & Scoped Rebuild Isolation

**What to build:** Make scrolling, filtering, tab switching, and chatting smooth on mid-range Android hardware when 50+ `Connected Device` cards are loaded. The Home Bento view lazily builds only the device cards within the active scroll viewport instead of instantiating all cards upfront; light and dark themes are cached instead of reconstructed on every state notification; the root app shell isolates controller updates below the top-level app container so hidden tabs do not rebuild while the user interacts with another tab or streams replies from the Assistant.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] Scrolling the Home screen with 50+ `Connected Device` items only builds cards near the visible viewport rather than mounting every card at once, while preserving the greeting header, `Home Briefing`, horizontal room/category filter bar, pull-to-refresh, and empty states.
- [ ] Light and dark theme definitions are reused statically instead of reallocated on controller updates.
- [ ] State updates occurring while one tab is active (such as streaming chat replies or toggling a device) do not trigger rebuilds of hidden tabs or recreate the top-level app container.
- [ ] Existing companion architecture boundaries (pure Dart core, UI decoupled from platform adapters and bridge vendor terms) and all existing widget tests continue to pass.
- [ ] Automated widget regression tests verify both viewport virtualization (with 50+ devices) and hidden-tab rebuild isolation.
