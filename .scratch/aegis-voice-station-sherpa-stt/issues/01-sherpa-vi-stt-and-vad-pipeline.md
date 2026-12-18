# 01: High-speed Vietnamese Sherpa-ONNX STT, ONNX Silero VAD, and refined speech segmentation

**What to build:** Upgrade the **Voice Station** speech-to-text and voice-activity pipeline so Vietnamese speech recognition on CPU-only **Home Node** hardware is fast, smooth, and free of Whisper YouTube hallucinations—adding offline `sherpa-onnx` Vietnamese Zipformer (`sherpa-vi`) as the default Vietnamese STT option alongside `faster-whisper` (`small`, `base`, `tiny`) selectable in the **Owner Console**, replacing raw RMS energy gating with PyTorch-free ONNX Silero VAD, adding pre-roll audio buffering, minimum speech-duration filtering, natural end-of-speech pause timing, wake-name `initial_prompt` hinting, and Whisper hallucination suppression.

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] **Assistant Core** settings and the **Owner Console** support selecting `stt_model` from `sherpa-vi` (offline Vietnamese Zipformer-30M-int8 via `sherpa-onnx`, defaulting cleanly for Vietnamese), `small`, `base`, and `tiny` (`faster-whisper`), while rejecting unsupported values and non-**Owner** **User**s.
- [x] The **Voice Station** local adapter supports offline `sherpa-onnx` Vietnamese Zipformer transcription when `stt_model` is `sherpa-vi` (and falls back gracefully to `faster-whisper` with a clear status/log message if `sherpa-onnx` or the local Zipformer model directory is missing).
- [x] Voice activity detection uses PyTorch-free ONNX Silero VAD (via `sherpa-onnx` / bundled ONNX runtime) before falling back to RMS energy VAD, so quiet background noise and clicks no longer trigger spurious STT calls.
- [x] The **Voice Station** utterance segmenter keeps a ~320ms pre-roll audio ring buffer so the first syllable of the wake name is not clipped, ignores transient noise bursts shorter than ~0.4 seconds without calling STT, and extends end-of-speech silence tolerance to ~0.8 seconds so natural mid-sentence pauses do not split commands in half.
- [x] The `faster-whisper` transcription path enables built-in `vad_filter=True`, passes an `initial_prompt` seeded with the active wake name and aliases, and filters out common Vietnamese/English Whisper YouTube hallucination phrases (such as *"Hãy subscribe cho kênh Ghiền Mì Gõ..."*) before logging or matching.
- [x] Optional voice packaging includes `sherpa-onnx`, defaults CPU thread count cleanly to 4 for multi-core CPU-only **Home Node** hosts, and updates the **Home Node** setup guide with instructions for installing `sherpa-onnx` and downloading the Vietnamese Zipformer and Silero VAD ONNX models.
- [x] Automated tests verify `stt_model` validation and **Owner Console** options, pre-roll retention, short-noise rejection (<0.4s), extended end-of-speech pause handling (~0.8s), `sherpa-vi` decoding + missing-model fallback, ONNX Silero VAD integration, `faster-whisper` `vad_filter`/`initial_prompt`/hallucination filtering, all without requiring live audio hardware or real model downloads.

## Comments

- Resolved on `feat/aegis-voice-station-sherpa-stt` in commits `189b8c5` and `b8d0656`. Verified with `node --check ui/app.js` and full offline pytest suite (`212 passed`).
