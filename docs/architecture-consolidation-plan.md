# Architecture consolidation — design and qualification plan

Status: **architecture approved for repository-only development**. This document does not assert implementation or test completion.

The functional baseline is PR #464 at `4b24e1aebef3b165cf49abb17fb74d6848168f9e`.
The original comparison baseline is main at `e316e4fece99ca48542539aa8bed91e79c6b01af`.
The stacked candidate must not change either upstream branch; if the baseline changes, review the delta and requalify the new exact head.

## Objective

Reduce the number of mechanisms that must be understood and changed together, not merely line count. Keep one production native transport owner and independent call, preview, recording and viewer lifecycles.

## Ordered implementation packages

| Checkpoint | Scope | Acceptance |
|---|---|---|
| R1 | Baseline contracts; preserve the P126 historical profile and map its build, test and operational dependencies. | Existing P behavior characterized; legacy assertions classified; no loss of historical evidence or safety tests. |
| R2 | Unified-only production transport and dependent legacy lifecycle; isolate obsolete media-owned Ring Episode. | No standalone subprocess path or fallback, no listener pause for preview, no new owner before cleanup proof; preserve HA entities and diagnostic compatibility. |
| R3 | Extract bounded WebSocket send, per-viewer session, audio state and attached viewer control. | Equivalent authorization, admission, four viewer slots, one answering principal, sink retirement, explicit microphone, local exit and terminal semantics. |
| R4 | Split synchronous native event parsing from runtime lifecycle transitions, using existing ring_event.py, call_state.py and door_outcome.py where appropriate. | Single ordered reader, process-scoped state, identical generation attribution, Ring deduplication and terminal proof. |
| Deferred | Remove historical ELF from distribution, prune shared libraries or externally visible diagnostic APIs. | Requires additional evidence of remaining external consumers and separate qualification; not authorized by this design gate. |

## Non-negotiable invariants

- Home Assistant runtime is authoritative for the physical call and the only upstream media owner.
- Viewer admission, individual audio resources, attached reservations, call state, recording and local cleanup have distinct lifecycles.
- Three shared viewer slots and one PanelPRO slot; one answering principal. Duplicate or ambiguous Answer must not grant control to another viewer.
- An explicit caller-authorized action is required for transmission or Door/Gate. No automatic retry for a physical command. No implicit Hangup on local viewer exit.
- Preserve process identity, native generation, dispatched generation, call attribution, bounded queues, warm leases, retirement/quarantine, and remote terminal proof. Local EOF or timeout must not be interpreted as remote release.
- Preserve separate Telegram, HA and panel authorization and reauthorization policies; unify transport mechanics without weakening trust boundaries.
- Preserve recording consent, actual duration caps and exact call-end attribution. Do not promise pre-Answer audio unless the native stream supplies it.
- Do not modify the native protocol, comelit-v4, existing binary artifacts, version, or public interfaces outside an explicitly reviewed exception.

## Verification and release

At each independently reviewable checkpoint, record the exact commit and test outcomes. Run the existing **full** offline safety, Python, browser and package checks, as well as pinned HA recorder contract (even when path filters do not trigger it). Add fault-injection coverage for cleanup, stale generation, duplicate Ring/Answer, permission revocation, per-viewer retirement, simultaneous recording/viewing, and repeated entry. Keep historical P126 replay in a separately reproducible profile instead of deleting evidence or weakening test assertions.

Final qualification: independent Critic and Architect review of exact candidate SHA and diff from P; report pass, skip, failure and limitations separately. Do not confuse repository qualification with physical acceptance. No merge or deployment until the functional baseline is accepted and the candidate's qualification and operator decision are explicit.
