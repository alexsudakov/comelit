# Индекс evidence и исходников

Источники указываются ссылками; оригинальные raw captures, proprietary APK/DEX и чувствительные runtime logs не включаются в публичный Git. Для evidence фиксировать exact source SHA, source locator, hash при наличии, условия наблюдения, метод, результат и уровень доказанности (PROVEN_STATIC, PROVEN_OFFLINE, CAPTURE_VALIDATED, OBSERVED, PARTIAL, NOT_PROVEN, REJECTED, BLOCKED).

## Source navigation
- [Runtime](../../custom_components/comelit/runtime.py): native process, scoped preview/attached control, Ring and call state.
- [Media transport](../../custom_components/comelit/media_transport.py), [manager](../../custom_components/comelit/media_session.py), [supervisor](../../custom_components/comelit/supervisor.py), [attached media](../../custom_components/comelit/attached_media.py), [ring media](../../custom_components/comelit/ring_media.py), [camera](../../custom_components/comelit/camera.py).
- [Mini App](../../custom_components/comelit/miniapp/), [frontend](../../custom_components/comelit/frontend/), [tests/miniapp](../../tests/miniapp/).
- [Research/media/v1](../../safety-poc/research/media/v1/), [native tests](../../safety-poc/tests/native/), [offline safety](../../safety-poc/scripts/dev_v2_offline_safety.sh).
- [P128 preview C](../../safety-poc/research/media/v1/entrance_p128_preview.c), [P128 transform](../../safety-poc/research/media/v1/entrance_p128_unified_transport_transform.py), [P128 harness](../../safety-poc/tests/native/p128_unified_transport_harness.c), [build](../../safety-poc/research/media/v1/build_p128_unified_transport.sh), [BUILD_INFO](../../safety-poc/research/media/v1/P128_BUILD_INFO.txt), [provenance](../../safety-poc/research/media/v1/P128_BUILD_PROVENANCE.txt).
- [Base C source](../../safety-poc/research/door/v1_5_7/comelit-v4-persistent-ctpp-door.c), [protocol research docs](../research/), [Issue #319 history](https://github.com/alexsudakov/comelit/issues/319).

## Promoted protocol facts and historical inputs
P76/P77 research (PRs preceding [#80](https://github.com/alexsudakov/comelit/pull/80)): frozen self_activation.pcap, SHA256 f15bb1922f55237bfaeb570bd288f7023e0196c05e878dfdaa76ad165bbc044a, historical reported P77 extraction: 8-byte wrapper→RTP PT99 H.264, single NAL/FU-A; 1210 packets, 617 AUs, 603 decoded frames, H.264 Baseline level 3.0 320×240, PT8 PCMA 8 kHz mono 24.1s. These are capture-specific observations, not universal stream constants or proof of new runtime. Historical P77 extractor and receive-path docs locate in research/media/v1 and verify current existence. Raw Annex-B directly in UDP and RTP at offset 0 were rejected for that capture; generic 0x1800 ACK not video-only. Device 0x0008 ACK causal necessity was not proven at P77. Do not restart old P78 experiments or reuse their authorizations. Earlier archived 119-byte metadata-only observation was not evidence of video.

P126/R27 classification history: keep strict structural refresh ACK, don't falsely consume non-ACK frames, preserve single writer and bounded absent-ACK fail-closed. P127 historical Critic findings (Issue #319 2026-11-14): CTP inner_len is not opcode, parse validated inner_body; SHA/time/generation not physical call identity; bounded ledger snapshot isolation. P128 supersedes the incomplete P127 route; check actual code and current tests, don't blindly reapply old findings.

Official-app active-preview incoming Ring evidence (PR #334 / Issue #319): observed old preview remote RELEASE then new INVITE ~130 ms later, old MEDIAREQ26 STOP after INVITE on same upstream. Different transaction connection pair is scoped attribution, not global call ID. This is not a capture of ordinary viewer close and not proof of P128 release ordering correctness.

## Runtime evidence to request privately
| Bundle | Environment | Use |
|---|---|---|
| p128_testA / logs.log / input RTP summary / listener markers / recorder | CT122 | Exact P128 ordinary-close failure and RCA |
| p128 qualification reports, immutable worktree and build receipts | CT122 | Exact P128 VERIFY/Critic and native provenance |
| comelit-physical-acceptance-20261122 / REACCEPTANCE_REOPEN_AFTER_RING.md | CT122 | Historical #359/#360 teardown/handoff issues, not same-cause proof |
| Frozen self_activation.pcap, official app media/close/Ring captures, DEX/native derived evidence | CT120 | Protocol generation and teardown comparison; inventory exact paths/hashes before use |
| P127/P128 lineage, prior #319 reports | CT122 | Historical findings; read-only, no resume |
| Current HA logs/entity/installed hashes | HA | Fresh read-only preflight and acceptance |

No claim that all old local files still exist. Ask owner for exact console location if missing; prefer sanitized extraction at source. P128 live Test A lacks wire capture of failing packet and native stderr details, so exact libnice reject cause remains NOT_PROVEN. Use official libnice 0.1.22 source and existing captures first; only propose new bounded live capture if offline gap materially blocks progress, with separate authorization and local handling.

## P129 ACK follow-up (2026-12-07)

| Evidence | Location | Meaning |
|---|---|---|
| P129 offline build identity | safety-poc/research/media/v1/P129_BUILD_INFO.txt | Exact inputs, reproducible A/B output hashes, and packaged b30 native helper |
| P129 qualification and limitations | docs/codex-completion/P129_ACK_FOLLOWUP.md | Capture-derived ACK behavior, tests, and outstanding gates; not a native VERIFY receipt |
| P129 status markers | docs/codex-completion/P129_BUILD_PROVENANCE.txt | Current local qualification and publication state |

## P136 b48 physical acceptance (2026-12-16)

[B48 physical acceptance](B48_PHYSICAL_ACCEPTANCE.md) records sanitized derived results, exact installed b48 identity, original A5a verdict and remaining limitations. Raw observer bundles and independent qualification receipts remain with the operator; request them privately by exact candidate if required. Do not publish raw event identifiers or internal logs.
