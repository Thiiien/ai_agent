# 05: Slim Icon-Only Bottom Navigation & Scroll Bottom Clearance Across All Tabs

**What to build:** Make the docked bottom navigation bar sleeker and more compact while ensuring scrollable content on every tab can always scroll completely above the bottom navigation bar, the protruding center Assistant button, and the Android system navigation/gesture bar. The bottom bar adopts an icon-only compact height (~52dp) matching the reference layout with a smaller 48dp center `+` Assistant button, full tooltips/accessibility semantics, alert badges, and >= 48dp touch targets; all 4 scrollable tabs use dynamic safe-area bottom clearance so the last cards, switches, and buttons never sit behind the bar when scrolled to the end.

**Blocked by:** None (Tickets 01–04 are resolved; can start immediately).

**Status:** ready-for-agent

- [ ] The bottom navigation bar is slim (~52dp content height, icon-only without redundant double safe-area stacking), with a compact 48dp center `+` Assistant button, tight notch clearance, alert badge on the Alerts icon, >= 48dp touch targets, and full `Tooltip` + `Semantics` labels for every tab.
- [ ] All 4 scrollable tabs (`Trang chủ`, `Công việc & Phiên`, `Thông báo & Phê duyệt`, `Cá nhân & Thiết bị`) apply dynamic bottom scroll clearance accounting for the docked bottom bar, OS bottom inset, and protruding center `+` button so the final item in each scrollable list can scroll completely above the bar and FAB.
- [ ] Automated widget tests verify the slim bar height, >= 48dp touch targets/semantics, and geometric scroll clearance proving the last item scrolls fully above the bottom navigation bar and center `+` button even with simulated Android bottom system insets.
- [ ] All existing Flutter tests, architecture boundary checks, and static analysis pass with zero issues.
- [ ] A fresh Release AOT APK builds cleanly and installs on the connected Android device with zero crashes.
