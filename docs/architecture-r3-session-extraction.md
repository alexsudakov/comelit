# R3: request-local WebCodecs lifecycle and audio boundaries

## R3a / R3b

The endpoints still authenticate and resolve targets in `miniapp/views.py`.
Both endpoints delegate to the same per-request `WebCodecsViewerSession.run`.
The original lifecycle body is moved unchanged after the bounded sender
extraction (AST equality excluding only the method name). Existing
authorization callbacks, native owner identity, shared `SESSION_REGISTRY`,
lease acquisition, receive watcher, teardown and error/eos paths are not
duplicated. Diagnostics retain their original logger namespace.

`WebCodecsSender` isolates the send half of the session. It keeps HA access
checks for every send, the existing three terminal JSON exceptions, receive
watcher provenance, timeout/stall accounting, and cancellation propagation.
It creates no task, queue or owner.

## Regression contract

Before extracting the lifecycle, the existing production R2b/R2c tests
characterized multi-view, explicit attached call control, recording
independence and teardown; the six new sender tests characterize the output
boundary. The active tests remain active. Tests that previously inspected
the method in `views.py` now inspect its exact destination; the runtime
harness loads the session module alongside its isolated aiohttp/controller
stubs and patches the actual executing dependency.

- `test_attached_multiview.py`: four independent viewer slots, three Telegram
  and one wall panel, shared native upstream, one answering principal,
  refused excess slot, retirement/quarantine and real local RTP fanout.
- `test_controller_runtime.py`: attached owner and generation checks,
  panel session revoke, explicit end, viewer close/rejoin, independent audio
  and video behavior, recording ownership, and teardown proof.
- `test_issue360_webcodecs_cancel_runtime.py`: actual handler cancellation,
  peer/server close distinction, activity and absolute timeout, independent
  lease retirement, release before source join, bounded terminal errors.
- `test_issue319_call_handoff_reason.py`: actual AST cancellation guards
  and exactly-once summary moved to the new lifecycle module.
- `test_websocket_sender.py`: access recheck, terminal JSON-only exception,
  no binary on revoked access, receive-side peer evidence, send timeout,
  checked send errors and propagation of cancellation.

No device or production acceptance is inferred from these offline scenarios.

## R3c

`WebCodecsViewerAudio` owns only the current viewer's audio subscription,
coalesced latest RX frame, TX binding interaction and wall-panel pacer. The
session supplies live callbacks for current lease/owner identity, current
authorization, attached principal, binding revision, independent A/V state and
attached control fields. No authority snapshot, new owner, registry, queue
or task is introduced (the existing viewer queue and panel pacer are reused).
The session still parses the existing bounded JSON actions, handles exact
call ownership/hangup through the existing attached controller, and schedules
one audio flush at the original queue position. The audio object performs only
the existing audio action/PCM/flush/revoke operations. Both RX freshness and
TX authorization are checked again at the existing use points.

`test_webcodecs_viewer_audio.py` adds independent tests for explicit claim
with exact numeric revision, unauthorized/stale claim, observer isolation,
panel paced-frame revision loss/clear, RX coalescing and revoke before flush.
The existing full handler, multi-view, panel pacing, recorder and scope
tests remain active.
