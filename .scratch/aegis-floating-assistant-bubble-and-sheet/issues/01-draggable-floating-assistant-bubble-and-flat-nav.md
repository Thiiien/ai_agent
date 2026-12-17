# 01: Draggable floating Assistant bubble and flat 4-tab bottom navigation

**What to build:** Replace the center-docked `+` chat button and notched bottom navigation bar in the Aegis Companion app with a flat, evenly spaced 4-tab bottom bar and an in-app circular floating **Assistant** button that users can drag freely anywhere within the safe viewport area. The bubble starts at the bottom-right corner above the bottom bar, stays exactly where the user drops it (no edge-snapping), remembers its dropped position while switching tabs during the app session, hides while **Assistant** chat or pairing is active, and cleanly separates tap (open **Assistant**), stationary long-press (Quick Assist voice), and drag (reposition without triggering tap or voice).

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] The bottom navigation bar has no center notch or center gap and distributes the 4 main tabs (`Trang chủ`, `Công việc & Phiên`, `Thông báo & Phê duyệt`, `Cá nhân & Thiết bị`) evenly in a flat bar.
- [x] Bottom scroll clearance on scrollable tabs is reduced to match the flat bottom bar without leaving excess dead space for a protruding center FAB, while still keeping the last card completely unobstructed by the bottom bar.
- [x] A circular 52dp floating **Assistant** button styled with the primary color, subtle elevation, and an assistant icon (`auto_awesome`) floats inside the Companion app above the 4 main tabs without requiring Android system overlay permissions.
- [x] Dragging the floating button moves it freely across the screen and leaves it stationary wherever it is released (no auto-snap to left or right edges), clamped inside the safe area between the AppBar and the bottom navigation bar and within horizontal viewport margins.
- [x] Releasing a drag does not accidentally open **Assistant** chat or trigger Quick Assist voice; tapping opens **Assistant** chat; long-pressing while stationary triggers Quick Assist voice.
- [x] The floating button hides when **Assistant** chat is open (and on the unpaired screen), and reappears at its last dropped position when returning to the main tabs or switching between the 4 main tabs during the same session.
- [x] Automated widget tests verify the flat 4-tab bar layout, scroll clearance, free-drop dragging, safe-area clamping, tap/long-press/drag gesture separation, and position retention across tab switches.

## Comments

- Resolved on `feat/aegis-floating-assistant-bubble-and-sheet` in commits `5785e80` and `e025ac4`. Verified with `flutter analyze` (0 issues) and `flutter test` (106/106 passed).
