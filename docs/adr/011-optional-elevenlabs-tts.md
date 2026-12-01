# ADR-011: Optional ElevenLabs TTS with Kokoro fallback

**Status:** Complete
**Last Updated:** 2026-12-01
**Decision:** Accepted

## Context

[ADR-003](003-kokoro-tts-bm-george.md) chose local Kokoro speech and ruled out cloud TTS for privacy and latency. An operator may still want replies spoken in a particular voice, such as an ElevenLabs clone of their own, and accept that the spoken text is sent to ElevenLabs to get it.

## Decision

`TTS_BACKEND=elevenlabs` selects `ElevenLabsTTSAdapter`, an opt-in backend set per process. Kokoro stays the default.

- **Request.** `POST /v1/text-to-speech/{ELEVENLABS_VOICE_ID}` with `ELEVENLABS_MODEL_ID` (default `eleven_flash_v2_5`, the low-latency model) and `output_format=pcm_24000`. The PCM is written as 24 kHz mono WAV, so clip storage, MIME type and playback are unchanged.
- **Fallback.** Any failure (HTTP error, exhausted key quota, timeout after `ELEVENLABS_TIMEOUT_S`, empty audio) falls back to Kokoro for that clip, so every turn still gets audio. Kokoro stays loaded through `warmup()`.
- **Privacy.** Only the markdown-stripped text of each clip leaves the machine. Logs carry the turn id, clip id, character count, latency and failure reason, never the text or the key. The key is excluded from the settings repr.
- **Scope.** The setting is per process, so a multi-person deployment chooses per instance ([ADR-008](008-per-tenant-backend-routing.md)). A process left on the default never contacts ElevenLabs.
- **Cost.** ElevenLabs bills per character of each status and main clip. A dedicated API key with only the text-to-speech permission and a monthly credit cap bounds spending; when the cap is reached the backend falls back to Kokoro.

## Consequences

- Spoken replies on an opted-in instance are sent to ElevenLabs.
- Each clip waits on a network round trip; failures cost at most `ELEVENLABS_TIMEOUT_S` before the Kokoro fallback.
- The `TTSAdapter` protocol is unchanged.

## Related Documents

- [ADR-003](003-kokoro-tts-bm-george.md) — Kokoro, the default and the fallback
- [ADR-008](008-per-tenant-backend-routing.md) — per-process, per-tenant deployment
- [ADR-001](001-voice-transport-layer.md) — transport layer
