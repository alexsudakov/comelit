# P139 — план реализации и приёмки

[Требования](REQUIREMENTS.md) · [Архитектура](ARCHITECTURE.md) · [#399](https://github.com/alexsudakov/comelit/issues/399). Статус: owner-approved 2026-12-17, no dispatch. База 03f819142f17cae877a50128211f0ae7b16c772f. P139A research merged #404; no runtime qualification. #402 direct/static evidence remains separate, reconcile documentation before relying on it; #403 superseded by #404, no duplicate merge. Preserve #401 historical archive. Existing B48 physical baseline is limited to tested scope; not proof of new audio/call functionality.

## Этапы результата (не предписанные Hermes роли или карточки)

По решению владельца от 2026-12-17 в P139B/C реализованы preview RX/TX на существующем ICE в HA Card и Telegram Mini App, повторное открытие preview и явный Hangup неотвеченного attached-вызова. Peer RTPC OPEN учитывается после scoped capabilities текущего preview. Для TX также нужны совпадающий scoped MEDIAREQ OPEN и отправленный ответ RTPC. Это позволяет повторно использовать номер канала на том же ICE.

Issue #399 остаётся открытой до завершения остальных требований.

**OBSERVED (2026-12-20).** Реконструкция владельца дополняет preview evidence одним отвеченным входящим вызовом, где за scoped CONNECT ACK следует peer media exchange и PT8 в обе стороны. Scoped RELEASE ACK наблюдался отдельно от FIN, STOP и CLOSE. [Protocol reference §8.7](../comelit-protocol-reference.md#87-p139d--answer-и-hangup-входящего-вызова-2026-12-20)

**Реализация P139D.** Answer проходит через существующий P12 writer. После scoped CONNECT ACK native ждёт совпадающие динамические RTPC и short OPEN текущей транзакции и flush ответа RTPC. Критерии A2/A3/A6 проверяют scope, гонки, преждевременные и запоздалые ACK, независимые terminal proofs и политику 120/600. В A5 проверить локальный on/off динамика и очистку очереди при неизменных видео и микрофоне. Наблюдавшийся порядок сообщений, тайминги и номера каналов не являются тестовыми параметрами.

| Этап | Результат | Gate |
|---|---|---|
| P139A | Wire research for observed profile | #404 merged; reproduce critical correlation in offline implementation evidence |
| P139B | Native/HA audio RX/TX on existing owner, VOICE_STATUS fix, scoped channel negotiation, bounded IPC and mic gate | compiled generated native harness + backend tests, exact build provenance, qualified candidate; no live TX |
| P139C | Shared HA Card/Mini App full duplex preview, playback and mic UI, permission and failure handling, red phone-off icon replacing Mini App «Закрыть» with unchanged explicit app_exit semantics | actual browser suites + backend integration tests, no automatic mic activation |
| P139D | Incoming Answer/Hangup, authoritative call state and compatible automation, attached full duplex | incoming evidence sufficient for wire operations; approved R7/R9; offline call lifecycle tests |
| P139E | Integrated physical acceptance and HACS release | exact candidate, separate owner authorization for deployment and each bounded live scenario; release only after acceptance |

B/C may be one coherent CHANGE if economical; D separate outcome due to call semantics and evidence. Do not pre-create downstream cards or require Architect for every local fix. No active TX until binding and permissions qualified. If incoming evidence insufficient, report exact gap and propose minimal separately authorized capture (Answer/mute/unmute/Hangup in one incoming call where feasible), no speculative wire actions. P137 VIP token, P138 gate, #356 unrelated attached issue remain outside scope unless direct regression.

## Acceptance matrix
| ID | Offline acceptance |
|---|---|
| A1 | Correct wrapper/length/channel/endianness, RTP seeds, modulo wrap, 20 ms pacing, no double wrapping, known frozen capture correlation with dynamic IDs, invalid flags/length/foreign channel rejected |
| A2 | Peer/local channel direction, interleaved RTPC/MEDIAREQ, duplicate/replacement OPEN, STOP including zero-channel ambiguity, stale generation and cross-call packets; no TX before binding and explicit authorization |
| A3 | VOICE_STATUS 0/1 never terminal, genuine scoped RELEASE and ACK still terminal; malformed/foreign/duplicate control, crossing release and cancellation |
| A4 | Full-duplex RX/TX, mute gap preserves valid RTP state, bounded queues, no stale audio after revoke, auth expiry, permission loss, peer STOP, owner replacement, network loss/reconnect/reload; second mic client rejected |
| A5 | Real browser tests for both hosts, permission denied/unavailable, user gesture/playback, capture cleanup, background, tab switch, stale WSS, audio error with video preserved, no preload/upstream duplication; red phone-off icon accessible name and unchanged explicit app_exit handler/authority |
| A6 | Answer/Hangup one-shot, correct native scope, early/late/foreign/duplicate ACK, partial flush, peer release crossing, unknown outcome no retry, state never synthesized; ringing deadline, confirmed Answer cancels unattended deadline, 600 s answered cap one-shot scoped Hangup without synthetic idle tested |
| A7 | Existing Ring dedup, handoff, recording/snapshot, Telegram, ordinary viewer close vs explicit exit, 600/60/100/120/3300/660 limits, reservation proof and P135 recovery, Door/Gate one-shot, surveillance and auth compatibility |
| A8 | Exact packaged native build with pinned recipe/inputs/dependencies and BUILD_INFO; generated-source compiled harness, existing test suites and GitHub checks; no fake evidence |

Use existing tests, extend rather than duplicate/weaken. Read current base-owned [.dev/hermes-dev.yaml](../../.dev/hermes-dev.yaml), workflows, [ACCEPTANCE](../codex-completion/ACCEPTANCE.md). Official VERIFY: pytest tests/miniapp, compileall, four node checks, offline-safety; real browser suites viewer.browser.cjs/webcodecs.browser.cjs and relevant native compiled harness required. GitHub test/offline-safety/validate-hacs per effective policy. Independent Critic for safety-sensitive paths on same immutable candidate. No direct candidate tests in Codex shell on Hermes route; supported preliminary_verify diagnostic only. Native host build separately authorized if unavailable in sandbox. No rebuild unchanged inputs.

## Physical acceptance (proposed coverage, NOT AUTHORIZED)
Read-only exact installed candidate/BUILD_INFO, listener READY, no conflicting owner, known reservation, baseline counters. Owner agrees exact test budget and sequence before OPS.
1. Preview on HA Card and Telegram Mini App: moving video, audible RX, explicit mic permission, simultaneous intelligible speech in both directions, mute/unmute, no unexpected mic, close/reopen and independent terminal proof.
2. Incoming call: one Ring/event, recording/snapshot, explicit Answer, attached audio/video, simultaneous speech, mute/unmute, explicit Hangup and scoped terminal/STOP/CLOSE, listener READY and reservation released.
3. Incoming during preview: safe handoff, no duplicate Ring/owner, no stale TX; verify unanswered/ignore and ordinary close semantics within agreed budget.
4. Permission denial, background/network loss and safe local cleanup; no unintended Hangup or auto TX. Verify real target Telegram WebView capabilities and HA browser. Acoustic latency/echo/intelligibility judged by owner; do not claim acoustic PASS from packet counters. No Door/Gate operation required unless separately authorized.
Stop next live steps on failure or ambiguous ownership, no automatic retry. Record exact SHA, observed results and untested limits. Rollback only within separate authorization.

## Execution and publication
Before task formation read current [Hermes general contract](https://github.com/alexsudakov/hermes-dev-v2/blob/main/docs/project-instructions-general.md), installed skill/runtime and project policy. Native Auto selects route/mode/decomposition; one result-oriented CHANGE with scope and acceptance, Developer may investigate and fix related lifecycle/race/error paths. Host freeze, official VERIFY/Critic and protected FINALIZE separate from Developer. Preserve corrective budget/lineage, STOP/HOLD, actual topic and notify+wake; no polling. No dispatch or implementation authority from this document. Default future target qualified PR-only unless owner explicitly authorizes merge; verify effective publication policy. No deploy/live/credentials changes by merge. If owner chooses local Codex instead, agree independent qualification route without fake Hermes receipts or bypassing gates. Final report result, exact candidate, checks, PR/commit, publication, physical evidence, limitations and owner decisions.
