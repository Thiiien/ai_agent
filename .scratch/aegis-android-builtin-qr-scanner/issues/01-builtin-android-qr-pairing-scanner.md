# 01: Built-in Offline Android Camera QR Pairing Scanner

**What to build:** Replace the broken external ZXing Intent shortcut on Android with a built-in, 100% offline in-app camera QR scanner (`zxing-android-embedded`) so the user can tap "Quét Mã QR" on the pairing screen, scan the pairing QR code from Owner Console (`aegis.pair.v1` JSON or `aegis://pair`), and pair their `Companion Device` with `Assistant Core` in one tap without installing any third-party scanner app or depending on Google Play Services.

**Blocked by:** None (can start immediately).

**Status:** ready-for-agent

- [ ] Tapping "Quét Mã QR" on Android requests `CAMERA` permission on demand (never at app boot) and opens an in-app portrait camera QR scanner with Vietnamese prompt text, returning scanned QR payloads straight into the existing pairing verification flow.
- [ ] Canceling/backing out of the camera scanner returns cleanly to the pairing screen with zero error banner; denying `CAMERA` permission displays a clear, friendly Vietnamese message (never raw `PlatformException` details).
- [ ] Pending camera permission and scanner results are cleaned up safely on rapid re-requests and activity teardown (`onDestroy`).
- [ ] All companion architecture boundaries (pure Dart core, UI decoupled from platform adapters), Flutter unit/widget/contract tests, static analysis, and Android Gradle unit/compile verification pass cleanly.
- [ ] A fresh Release AOT APK builds cleanly and installs on the connected Android device with zero crashes.
