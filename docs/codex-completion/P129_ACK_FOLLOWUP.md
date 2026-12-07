# P129 preview control-ACK follow-up

Date: 2026-12-07

## Status

A local candidate based on `ba5a64056e531be27de0194e6cf5f8723cbcfd6c` was implemented in the isolated CT122 worktree. It packages version `1.7.32b30`. It is not merged, deployed, or physically qualified. Native VERIFY and Critic verdicts are not claimed; independent review is pending.

## Evidence and diagnosis

Three authorized official-app captures contain a structurally matching CTP DATA frame with inner opcode `0x000c` and a two-byte inner body. The latest bounded b29 control-only capture also contains this frame during a moving preview. The official client answers the matching transaction with an empty CTP ACK whose peer acknowledgement advances by one. b29 consumed the request without sending that CTP ACK; transport-level ACK alone did not satisfy the transaction. b29 later failed its existing RELEASE proof and retained the media reservation. The exact causal relation is strongly supported by these captures; only candidate acceptance can confirm the correction.

No capture bytes, endpoint values, credentials, or media payloads are included here. Physical preview behavior on b30 is not yet tested. The last b29 reservation remains subject to the approved operator recovery procedure; no automatic deletion or cleanup was added.

## Change

The preview receiver now responds only when all existing CTPP request-id, parsed-envelope, connection, and reversed logical-address checks match, the preview is in ACTIVE or RELEASE, the frame is exact CTP DATA with inner length 2 and opcode `0x000c`, and its sequence is the next expected peer sequence. An exact retransmission replays the same cumulative ACK without advancing the cursor again. The ACK uses the existing single-writer transport queue and does not change call ownership, RELEASE state, RTPC close state, or reservation disposition. Queue/build/flush uncertainty stays fail-closed.

The native harness checks the emitted empty ACK bytes, exact sequence/ACK fields and roles, duplicate replay, stale/future sequences, an unrelated opcode, and that ACK transmission leaves the reservation and teardown gates intact. Existing normal-close and missing-ACK negative cases remain in the harness.

## Offline qualification performed

- Pinned offline native build completed; A/B generated source and binary matched. Native helper SHA-256: `7ae6987d76dfd38e23a82120cd66794ca82eacc3de95f6660b5800d78dd47aaf`.
- Native harness modes `attached`, default, `reconnect`, and `normal-close` completed successfully in the network-disabled build container.
- `pytest -q tests/miniapp`: 614 passed. Project offline-safety: exit 0, 2564 tests passed. `compileall`, the four acceptance JavaScript syntax checks, viewer browser tests, WebCodecs browser tests, and git diff --check passed.
- The first broad pytest -q invocation was not a supported project command and stopped at collection because safety-poc/src and the repository namespace path were not on PYTHONPATH. It is not counted as a test pass or as an acceptance failure; project-defined suites were run separately.
- The PCAP SHA negative-control output PCAP_SHA256_GATE=FAIL is expected by its test, which asserts that the pre-fix negative control fails that gate.

Exact build inputs and hashes are recorded in [P129_BUILD_INFO.txt](../../safety-poc/research/media/v1/P129_BUILD_INFO.txt); this report is the qualification state, not a native VERIFY receipt.

## Next

1. Run the independent review against this frozen candidate and report it separately from native VERIFY/Critic.
2. Recheck the latest GitHub base and project-owned publication/HOLD state before publication.
3. Run supported GitHub checks/package, then follow the already authorized merge and installation route without changing the existing reservation during build or copy.
4. After the installed b30 listener is verified READY/idle, perform only the bounded Entrance preview acceptance. Keep the reservation on any ambiguous RELEASE/CLOSE outcome. Ring and Door/Gate remain outside this camera test.
5. Update the acceptance matrix with exact installed identity and observed result. Do not equate transport ACK, video delivery, or process exit with remote media release.

## Independent review update

Local review R1 of PR #373 at 5788d93117de3ee7b3504901ce7f66328575c729 found one P1: an identical retransmission while its control ACK is pending could be rejected as UNCERTAIN. The code now coalesces that duplicate with the existing pending ACK. The regression harness uses its block_write fixture to force EWOULDBLOCK, confirms the framed ACK remains byte-identical while pending, then flushes it and checks replay. Review R2 of the final exact head remains pending; this is separate from native Hermes VERIFY/Critic.
