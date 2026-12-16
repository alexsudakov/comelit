# P136 b48 — physical acceptance (2026-12-16)

**B48_PHYSICAL_ACCEPTANCE_PASS** is the reported physical verdict within the tested scope, with the limitations below. This is a sanitized derived record of the owner-forwarded Hermes report, not a native VERIFY or Critic receipt and not a claim that the stable version has been installed.

## Identity

- Installed version: `1.7.32b48`, GitHub main `0b8ff6b7035579c7e59b49c8cdcb90aad0eeb94e` (PR [#397](https://github.com/alexsudakov/comelit/pull/397)).
- Installed component tree matched 74/74 files (reported tree `304d4deea20470b8104db469b78405862c27aa69`).
- Packaged/running native comelit-v4 SHA-256: `fd10805ca09f58de291266de94963994d01c504e22dfd11e0a976f134bf03582`; comelit-media SHA-256: `b046e50bc9927c8947e9811cee20276d945c989389abe5ac37a6ee46a5416dab`.
- Four physical Rings (three planned, one additionally approved); owner operated the UI. No scripted Ring or camera OPEN, Door/Gate action or HA mutation by the observer.
- Full primary evidence remains with the operator; no private event/device identifiers, raw logs, capture data, credentials or internal network details are published here.

## Physical results

| Call | Scenario | Evidence / result |
|---|---|---|
| 1 | Ring during preview, handoff, attached video, ordinary viewer close | One initial attached source-open failure; subsequent owner-initiated retry delivered 1448 video units, 15 keyframes, zero errors. Call stayed active after viewer close; auto-completion at 121.2 s, scoped RELEASE/ACK and STOP/CLOSE, reservation absent. |
| 2 | Preview → Ring → attached → explicit Mini App exit | 615 video units, 7 keyframes, zero errors. Scoped explicit exit ACK, call terminal at 34.5 s, watchdog did not fire; STOP/CLOSE and reservation release. |
| 3 | Unanswered Ring from idle | No viewer joins; snapshot and recording observed; auto-completion at 120.7 s with scoped ACK and media terminal. |
| 4 | Ring → attached → ordinary close → reopen → maintain viewer past deadline | Two successful joins. At 120 s the call remained active; after final viewer close, EXIT_SENT after approximately 35 ms, followed by ACK, call terminal and STOP/CLOSE. Call duration 207.3 s. |

Across four calls: one `comelit_ring` per physical Ring, at most one upstream media owner, recordings completed 4/4 (target 20 s), snapshots observed, reservation released 4/4, listener READY with unchanged epoch during the call tests, no unconfirmed release reported. These observations establish the tested #319 handoff path; they are not exhaustive retransmission or fault-injection coverage.

| Session scenario | Status / limits |
|---|---|
| A1–A4, A6–A7 (operator test labels, not the A01–A20 release matrix) | Previously functionally accepted by owner; not repeated; individual records not retained in this observer bundle. |
| A5a | Functional PASS: two previews, first binary 2.50/3.36 s, 1075/339 video units, 12/5 keyframes, zero decode errors, STOP→terminal 200/301 ms, reopened after 125 s background. Original observer verdict `FOREGROUND_UI_OR_READINESS_NOT_CONFIRMED` retained: second open after observer stopped, shorter than 25 s, source-task completion not separately evidenced, exact 100 s inactivity expiry not proven because WSS closed via client_close earlier. |
| A8 | 12 natural listener rotations with READY recovery, normally 11–16 s; one provider HTTP 500 incident recovered in 5 min 42 s. Graceful close COMPLETE not observed in any rotation (timeouts/native exit 6). Abnormal exit with supervisor recovery is allowed by the b48 contract; this does not demonstrate successful graceful close or remote release. |
| A9 | HA Card WebCodecs: 499 units, 7 keyframes, zero errors, 21.4 s, terminal released. Initial outdated JS invoked HLS; full client reload restored current WebCodecs path. |

Post-test reported: READY, call idle, no reservation or viewer/media owner, recovery false, one listener helper, no HA mutation. Board clear and ESTOP absent were reported at the end of testing, not a standing authorization.

## Remaining observations and evidence limits

- Telegram delivery from HA: NOT_PROVEN (HA could not reach Telegram API); integration automation trigger, snapshots and recordings observed. Do not equate trigger with delivery. Environment diagnosis separate.
- Warm park: NOT_OBSERVED in this physical bundle, not applicable to the tested sequence. The absolute media ceiling and fault/race cases require existing offline evidence rather than extrapolation from four calls.
- One failed attached open recovered on a subsequent explicit owner request. Root cause unproven; fail-closed behavior observed. No automatic retry.
- Legacy Lovelace resource returned HTTP 404; follow frontend update instructions. No HA resource mutation performed.
- Different recorder counts over different time windows do not independently establish a counting defect.
- No new physical Door/Gate test; preserve historical evidence and distinguish protocol/service result from physical outcome.
- The owner directed proceeding to final acceptance and stable release without an additional 72-hour observation window or new planned physical calls. This does not convert NOT_PROVEN evidence into PASS. Qualification and publication gates still apply.

## Release matrix cross-reference

Refer to [ACCEPTANCE.md](ACCEPTANCE.md) for all A01–A20 criteria. Physical support here: A02 (READY recovery), A03 (preview/reopen), A06–A07 (Ring/handoff), A09–A10 (recording/snapshot/attached), A12–A13 (HA Card/Mini App), A20 (normal release and readiness). A01 has installed identity readback for b48 only. A08 requires offline attribution coverage; A04–A05, A11, A15–A19 and remaining A20 error paths require qualification evidence as applicable. A14 is partial because Telegram delivery is not proven. Independent qualification and any owner disposition of material evidence gaps must be recorded before stable release; no synthetic PASS is implied by this report.
