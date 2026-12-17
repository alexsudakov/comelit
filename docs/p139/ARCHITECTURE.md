# P139 — целевая архитектура (предложение)

[Требования](REQUIREMENTS.md) · [План](DEVELOPMENT_PLAN.md). База 03f819142f17cae877a50128211f0ae7b16c772f. Расширение P128/P136, не замена транспорта.

```mermaid
flowchart TD
  A[HA Card] --> C[Shared frontend]
  B[Telegram Mini App] --> C
  C <-->|Authenticated WSS| H[HA integration]
  H <-->|Scoped control and bounded audio IPC| N[Existing native helper]
  N <-->|Existing ICE component: CTP and wrapped RTP| D[Comelit]
  H --> S[Authoritative call state and existing media leases]
```

## Границы ответственности
Frontend: WebCodecs video без изменений fallback; Web Audio/AudioWorklet как предпочтительный путь PCM capture/playback, getUserMedia с echo cancellation, bounded jitter/playout, resampling, явное user gesture, release tracks. Не навязывать конкретный browser API, если проверенный штатный вариант проще. Backend: существующая WSS auth/admission, версионированное различение video/audio/control сообщений, bounded frames, one mic owner, проверка current lease/generation на каждом действии, authoritative state projection. Native: единственный владелец ICE, CTP/P12 writer, RTPC, media generation, RTP serializer, pacing и scoped teardown. Codec conversion разместить в одном подходящем существующем слое после проверки стоимости; не дублировать. IPC расширить штатным ограниченным каналом, не создавать отдельный сервис или общий message bus. Точный формат IPC/WSS, sample format и scheduling — решение Developer в пределах этих границ; не передавать браузеру wire channel IDs или raw CTP commands.

## Wire contract и границы доказанности
[Protocol reference §8.5–8.6](../comelit-protocol-reference.md), [PR #404](https://github.com/alexsudakov/comelit/pull/404), [P139 direct/static evidence #402](https://github.com/alexsudakov/comelit/pull/402) (отдельный PR, не считать merged), [issue evidence](https://github.com/alexsudakov/comelit/issues/399#issuecomment-7787717799). §8.6 supersedes historical §8.5 BLOCKED for observed wire profile. Reported capture correlation: 2759 C2D PT8 packets, four contexts, three captures; packet-local signatures, not complete CTP reconstruction. Reproduce correlation offline before relying on it in implementation; no literal replay. Proprietary viper_channel_send internal chain unproven; existing ICE datagram primitive is candidate, not qualified TX.
- RTP v2 minimal header, PT8 PCMA 8 kHz mono, 160 samples/20 ms; random per-stream SSRC/seq/timestamp seeds, network byte order, modulo increments +1/+160 per transmitted frame; preserve stream across mute as observed. Wrapper observed 00 06 + LE16(inner length) + LE16(peer channel) + 00 00 + RTP. Scope to validated tunnel profile, no universal packet-length classifier. TX channel comes from peer short MEDIAREQ OPEN with matching scoped RTPC allocation/response; RX channel from local request. Never use RX profile, capture-specific IDs, CTP connection or SSRC as TX channel. Control via P12; media via existing selected ICE component, not guarded PseudoTCP writer, no double wrapper.
- Validate action/flags/address/channel and transaction/roles/generation; handle duplicate/interleaved control, no fixed global ordering. Peer STOP zero channel observed in teardown: establish scoped semantics before accepting; ambiguous STOP disables TX fail-closed, not call terminal or wildcard release.
- VOICE_STATUS 0x0070 len14 state at byte12 0/1 is not RELEASE. Correct legacy classifier and fixtures; true scoped RELEASE 0x000e remains independent. Voice status is not TX authorization. Preserve proven state/latch semantics; don't infer mute behavior solely from flag. Answer CONNECT 0x000c and Hangup RELEASE 0x000e are static leads, not incoming wire proof. Confirm with historical incoming captures and code; report gaps before live operations.

## Independent lifecycles
Persistent listener: existing READY/rotation/reconnect. Call: idle → ringing → answering → in_call → ending → idle only on scoped evidence; error on uncertain transport; intermediate labels proposed, not new wire states. Media: existing owner/admission/lease/STOP/CLOSE. Audio RX: negotiated → playing or muted locally → stopped. Audio TX: unavailable → bound/muted → transmitting only with explicit permission + current authorized mic lease + valid binding + allowed call/preview state; any invalidation closes gate before cleanup. No stale callbacks or queued audio after revocation. A new generation needs new authorization. Viewer lifecycle cannot fabricate call terminal. One upstream owner and one TX source; no forced takeover. Existing call completion, recording and reservation invariants remain independent. Answered deadline policy pending R7.

## Failure and observability
Bound frame size/rate and queue; drop late frames, no retry of uncertain wire control, no unbounded buffering. Existing error/diagnostic paths expose sanitized counters and state/reason classes, not audio content or credentials. On audio failure preserve video where safe; on transport loss use existing fail-closed cleanup and local admission recovery, not synthetic remote release. No new recovery timers beyond necessary bounded audio processing and existing limits. No automatic mic resume.
