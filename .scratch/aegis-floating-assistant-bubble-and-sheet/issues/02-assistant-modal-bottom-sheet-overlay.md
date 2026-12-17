# 02: Assistant chat modal Bottom Sheet overlay

**What to build:** Present the **Assistant** chat interface as a modal Bottom Sheet (~85–90% viewport height) overlaid on top of the active tab with a dimmed scrim whenever the user opens **Assistant** from the floating bubble, Quick Assist voice, **Home Briefing** actions, or an existing **Session**. Users can dismiss the sheet by tapping its close button, tapping outside on the scrim, dragging the sheet header downward, or pressing the Android system Back button, returning directly to the underlying tab with the floating bubble restored at its last dropped position.

**Blocked by:** 01: Draggable floating Assistant bubble and flat 4-tab bottom navigation

**Status:** resolved

- [x] Opening **Assistant** (via floating bubble tap, stationary long-press Quick Assist, **Home Briefing** shortcuts, opening a **Session**, or Quick Assist deep link) displays **Assistant** chat inside a rounded modal Bottom Sheet occupying ~85–90% of the viewport height over a dimmed scrim while the active main tab remains behind it.
- [x] The floating **Assistant** button is hidden while the modal Bottom Sheet is open and reappears at its previously dropped coordinates once the sheet is dismissed.
- [x] Users can dismiss the modal Bottom Sheet via the header close button, tapping the outside scrim, dragging the sheet header downward past a dismiss threshold, or pressing the system Back button; dismissing restores the underlying tab without losing its scroll or loaded state.
- [x] The chat composer inside the sheet adjusts cleanly for the on-screen keyboard (`viewInsets`) so the input field and send button remain visible and interactive while typing.
- [x] All existing **Assistant** chat capabilities — streaming responses, starter prompts, **Session** switching, voice input/locale toggle, and **Approval Request** actions — continue working inside the modal Bottom Sheet without regressions.
- [x] Automated widget tests cover opening the modal Bottom Sheet from the floating bubble and Quick Assist/Session flows, verifying the underlying tab remains mounted, dismissing via close button, scrim tap, downward header drag, and system Back, and ensuring keyboard inset handling does not cause overflow.

## Comments

- Resolved on `feat/aegis-floating-assistant-bubble-and-sheet` in commits `442836b` and `e025ac4`. Verified with `flutter analyze` (0 issues) and `flutter test` (106/106 passed).
