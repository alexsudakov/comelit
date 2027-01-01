# Comelit — consolidated production architecture

The candidate builds on functional baseline P, PR #464
(`4b24e1aebef3b165cf49abb17fb74d6848168f9e`).
It is a repository-only refactor. The native binaries, protocol, package
version and PanelPRO application are not changed by this PR. Physical
acceptance remains separate.

```mermaid
flowchart TD
    TG[Telegram Mini App] --> HTTP[Authenticated HA HTTP and WebSocket views]
    PP[PanelPRO] --> HTTP
    CARD[HA card] --> HTTP
    HA[HA entities / service] --> SUP[Runtime supervisor / explicit Door service]
    HTTP --> VIEW[Request-local WebCodecs viewer session]
    VIEW --> SEND[Bounded WebSocket sender]
    VIEW --> AUD[Lightweight per-viewer audio state and pacer]
    VIEW --> CTRL[Existing Mini App and attached controller]
    CTRL --> REG[Existing shared viewer registry]
    CTRL --> MGR[Preview lease manager]
    REC[Ring media / recording coordinator] --> MGR
    REC --> RUN[Persistent Comelit runtime]
    MGR --> TR[Runtime-bound preview transport]
    TR --> RUN
    SUP --> RUN
    CTRL --> RUN
    RUN -. synchronous parsing .-> PARSE[Pure native marker parsers]
    RUN --> NATIVE[Single native Comelit listener / media owner]
    NATIVE --> DEVICE[Comelit doorphone / gate]
```

## Boundaries and single sources of truth

| Responsibility | Code |
|---|---|
| HA integration and setup, supported Door/Gate buttons and service | `__init__.py`, `button.py`, `supervisor.py` |
| One persistent upstream; ordered reader, process/generation attribution, native call and output ownership | `runtime.py` |
| Preview admission, sharing, proof-aware cleanup | `media_session.py`, `media_transport.py` |
| Current Ring, call and Door value interpretation | `ring_event.py`, `call_state.py`, `door_outcome.py` |
| Recording consent, recording and viewer lifetime separation | Existing `ring_media.py`, `ring_audio.py`, recorder modules |
| Telegram, PanelPRO and HA HTTP authorization, endpoint routing | `miniapp/views.py`, existing session/controller |
| Per-viewer admission, receive watcher, video source and terminal cleanup | `miniapp/webcodecs_session.py` |
| Per-viewer audio subscription, TX binding invocation and pacer lifecycle | `miniapp/webcodecs_audio.py`, existing `panel_audio.py` |
| Bounded binary/JSON send, expiry and peer-close interpretation | `miniapp/websocket_sender.py` (current authority passed by session) |
| Shared viewer registry, H.264 framing/PyAV ownership | Existing `miniapp/webcodecs.py` |
| Attached principal / sink retirement / explicit call actions | Existing `miniapp/attached_controller.py` and runtime, used by session |

A viewer is never another native owner. The existing attached controller is
already the correct common source of authority; no replacement controller or
second registry was added. A viewer-local audio object only invokes the
existing owner under live session callbacks. Closing one viewer does not
implicitly end another viewer's recording or physical call.

## Changes by checkpoint

- R1: baseline characterization and historical reproducibility.
- R2a–c: eliminate standalone native preview launch and pause/resume,
  redundant Door forwarding and unattached standalone episode wiring.
  Keep current persistent listener shadow and retired public diagnostic keys.
- R3a–c: bounded output, request-local lifecycle and audio boundaries.
  Maintain explicit microphone, exact current authorization, TX revision,
  single answering principal, four viewer slots and proof-aware teardown.
  R3AB-01 restored the HTTP proxy's specific upstream error import and added
  502/504/cancellation regression tests and an unresolved-global audit.
- R4: extract synchronous Ring batch/adoption, exact call generation and
  Door marker parsing from the ordered reader. The runtime alone makes
  lifecycle changes and resolves operation futures. No second reader or
  asynchronous parsing path exists.

## Qualification limits

The pinned P126 replay runner preserves the historical tests against exact P;
its commit must remain reachable before any future squash/branch deletion.
The obsolete standalone executable is **not** removed from distribution by
this PR. That is a separate qualification task, since external consumers have
not been ruled out. No legacy safety assertion is silently removed:
see R2a/b/c migration manifests. The existing real local synthetic RTP fanout
test and existing HA recorder contract remain in the full qualification
workflow. The source and test results do not prove physical door actuation,
the live acoustics or the deployed device. Physical checks and operator
approval are separate gates; no merge or deployment is included.

See `architecture-consolidation-plan.md` for the acceptance contract and
`architecture-r3-session-extraction.md` for WebCodecs test coverage.
