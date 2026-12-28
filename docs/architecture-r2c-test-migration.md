# R2c: retire unreachable standalone episode plumbing

R2b made the persistent runtime the only native owner and made the previous
standalone status projection inert. This final cleanup is confined to that
retired route; it does not change listener shadow observation/containment,
native reader, current media-phase notification, preview admission/teardown,
attached recovery, or the native binary.

- Remove the unused media transport parameters on the internal Entrance
  button and supervisor and the unreferenced transport Door forwarding
  method. HA's supported entities/service and supervisor's actual one-shot
  dispatch are unchanged.
- Remove the no-op native-identity preparation and redundant explicit false
  pause flag from setup. Keep the static diagnostic identity and legacy
  constructor guard rejecting a true pause flag.
- Remove unattached RingEpisode forwarding from RingShadowController,
  RingShadowHook, and media manager. Keep the old snapshot keys/defaults,
  active phase and diagnostic terminal notifications, listener observations,
  and standalone RingEpisode evidence/implementation as historical material.

All modified pre-existing source test files are already replayed unchanged on
the pinned P snapshot via p126_historical_replay.py. Current tests retain the
same behavioral Door tests with the unused argument removed; native
provenance and P122 static tests now require the absence of the old forwarding
entrypoint. The old hook/ledger end-to-end assertion is historical; the active
replacement tests preserved listener observation and the compatible empty
episode shape. The historical ledger's tests remain independently executable.
The postinstall test verifies static identity and no setup identity prewarm.
