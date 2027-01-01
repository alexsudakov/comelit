# Comelit Telegram Mini App architecture

Status: embedded implementation baseline  
Date: 2026-09-27  
Repository: `alexsudakov/comelit`

## 1. Ownership boundary

The Telegram Mini App is a Comelit product surface and lives entirely inside the
Home Assistant custom integration.

Production runtime:

```text
Telegram Mini App
        |
        | HTTPS
        v
Home Assistant HTTP server
        |
        v
custom_components/comelit
        |
        +-- Mini App auth/session/views
        +-- shared comelit-card.js
        +-- HA state / registry / services / camera stream
        |
        v
Comelit runtime
```

There is no standalone Comelit application server, FastAPI service, Docker
runtime, Home Assistant Long-Lived Access Token, or Home Assistant REST/WebSocket
client in the Mini App path.

`llm-home-assistant-stack`, CT120 and CT123 are not production dependencies for
the Mini App.

## 2. One UI artifact

Both Lovelace and Telegram reuse:

```text
custom_components/comelit/frontend/comelit-card.js
```

Telegram hosts the same custom element from:

```text
custom_components/comelit/miniapp/index.html
custom_components/comelit/frontend/miniapp/host.js
custom_components/comelit/frontend/miniapp/styles.css
```

The Telegram host implements only the narrow `hass` surface already consumed
by the shared card:

```text
hass.states
hass.callWS(config/entity_registry/list)
hass.callWS(config/label_registry/list)
hass.callService(button, press, ...)
window.loadCardHelpers().createCardElement(picture-entity)
```

The host adapter does not expose a general Home Assistant API.

## 3. Home Assistant HTTP boundary

The integration registers public Home Assistant views under:

```text
/api/comelit/miniapp
/api/comelit/miniapp/session
/api/comelit/miniapp/bootstrap
/api/comelit/miniapp/state
/api/comelit/miniapp/door/{entrance|gate}
/api/comelit/miniapp/camera/{entity_id}/stream
```

The index and session-establishment endpoints are intentionally reachable
without Home Assistant user authentication because Telegram users do not have a
Home Assistant access token.

All state, Door and camera endpoints enforce the integration-owned Mini App
session.

Only frontend assets use the versioned Comelit static prefix:

```text
/api/comelit/frontend/<version>/...
```

The Mini App HTML itself is deliberately stored outside that static tree and is
served only by the dynamic `/api/comelit/miniapp` view, so the enable/configuration
gate and CSP cannot be bypassed through an alternate static URL.
The view inserts the static prefix registered at setup into every local asset
URL. Lovelace receives the same card URL and the card resolves its lazy
WebCodecs import relative to that URL. The integration manifest supplies the
version for both UIs. For the b46 candidate, the index links to assets under
`/api/comelit/frontend/1.7.32b46/` and keeps its public index URL at
`/api/comelit/miniapp`.

After an integration update and Home Assistant restart, reload open dashboard
clients and close and reopen the Mini App before using Entrance. An already
loaded old module continues to run until reload. Follow the
[frontend update steps](custom-card-architecture.md#updating-the-frontend).

## 4. Telegram authentication without a bot token

The browser sends raw `Telegram.WebApp.initData`.

The integration validates the `signature` field using Telegram's production
Ed25519 public key and the bot ID according to Telegram's documented
third-party validation algorithm:

https://core.telegram.org/bots/webapps#validating-data-for-third-party-use

The production Telegram public key is pinned in code:

```text
e7bf03a2fa4602af4580703d88dda5bb59f32ed8b02a56c187fe7d34caed242d
```

Validation also requires:

- bounded `auth_date`;
- valid Telegram user JSON;
- server-side Telegram user allowlist.

`initDataUnsafe` is never an authorization source.

The Comelit integration therefore does not require the Telegram bot token.

## 5. Short-lived in-memory sessions

After successful Telegram validation, the integration creates:

- a random opaque session token;
- a 15-minute in-memory session;
- one current random Door action nonce.

The browser receives only the session token in a cookie:

```text
HttpOnly
Secure
SameSite=Strict
Path=/api/comelit/miniapp
```

Sessions are intentionally not persisted. Home Assistant restart invalidates
them; Telegram can establish a new session from fresh `initData`.

Removing a Telegram user from the current allowlist invalidates that user's
existing session on the next protected request.

## 6. Home Assistant access

Because Mini App code executes inside `custom_components/comelit`, it uses
Home Assistant objects directly:

```text
hass.states
entity_registry
label_registry
hass.services
camera async_request_stream for ordinary surveillance cameras
direct PyAV reader for Entrance SDP
```

The browser receives filtered state and registry metadata. Telegram uses its
Mini App session cookie. The HA card uses Home Assistant authentication and
camera read permission, with a short-lived native signed WSS handshake.
Both enter the same WebCodecs handler and session registry. Neither receives
the SDP, an upstream URL, camera credentials or a HA long-lived token.

```text
one native attached inbound RTP transport
  -> one H264 recovery/rewrite state
  -> HA camera/ring SDP, video 17999 + audio 17808, for HA Stream
  -> Entrance WebCodecs SDP, video 18099, for the direct PyAV reader
```

The bridge keeps the WebCodecs RTP output inactive until PyAV binds port
18099. It then sends the cached SPS, PPS and complete IDR before enabling live
RTP to that sink. The existing bounded readiness check prevents activation
when the port cannot be confirmed. Incomplete or oversized access units are
excluded from the bootstrap.

The real-UDP late-subscriber harness is kept out of normal pytest collection:

```bash
cd /path/to/comelit
python3 tests/miniapp/tools/late_subscriber_rtp_harness.py \
  --module custom_components/comelit/h264_recovery.py \
  --label local-fua-green \
  --join-delay 2.5 \
  --total 8.0 \
  --out /tmp/comelit-late-subscriber.json
```

## 7. Surveillance cameras

The integration option `miniapp_surveillance_label` accepts a Home Assistant
label ID or label name.

Only `camera.*` registry entries carrying that label are added to the Telegram
Mini App surveillance surface.

The intercom entrance camera is selected independently by its stable Comelit
unique ID and is not duplicated in the surveillance list.

## 8. Door/Gate safety

The browser does not choose an arbitrary Home Assistant entity for actuation.

The shared card's selected button entity is mapped client-side back to one of
two semantic routes:

```text
POST /api/comelit/miniapp/door/entrance
POST /api/comelit/miniapp/door/gate
```

The server independently resolves the current entity ID from these stable
Comelit unique IDs:

```text
comelit_main_entrance_open_door
comelit_main_gate_open_door
```

Before invoking the service, the embedded boundary requires the current entity
to be available and to report `standard_press_allowed=true`.

One accepted request performs exactly one:

```text
hass.services.async_call(
    "button",
    "press",
    {"entity_id": ...},
    blocking=True,
)
```

There is no automatic retry.

The Mini App host also explicitly never retries an action request after a
failure.

### 8.1 One-time action nonce

Each authenticated session owns one current action nonce.

A Door request must include it. The server consumes and rotates the nonce
**before** awaiting the Home Assistant service call.

Consequences:

- replaying the same HTTP request cannot invoke a second Door operation;
- a network timeout after an ambiguous operation does not trigger an automatic
  retry;
- a later explicit user click can use the newly issued nonce.

A successful software call never asserts the physical Door effect.

## 9. Camera lifecycle

The shared Entrance card uses WebCodecs exclusively in both clients. The
Mini App stream grant, MSE and WebRTC endpoints accept only eligible
surveillance paths. A failed Entrance decoder, startup or source leaves the
card without video because delayed HLS playback is worse for this use case.
Recording, snapshots and public Home Assistant camera APIs retain their normal
paths, including the HA camera's independent `async_create_stream()` lease.

### 9.1 Do not expose the HA HLS capability to the WebView

Home Assistant's HLS endpoint contains a random stream capability token and is
itself intentionally usable without HA user authentication.

The embedded Mini App therefore keeps that HA HLS path server-side.

For each authorized camera open it creates a random, session-bound media grant:

```text
/api/comelit/miniapp/media/<media_id>/master_playlist.m3u8
```

The media grant stores the upstream HA HLS base path only inside Home
Assistant. Every Mini App playlist/init/segment request:

1. revalidates the current Mini App session;
2. rechecks the current bot ID and Telegram user allowlist through the session
   boundary;
3. verifies that the media grant belongs to that exact opaque session token;
4. allows only the closed HLS resource set:
   - `master_playlist.m3u8`
   - `playlist.m3u8`
   - `init.mp4`
   - numeric `segment/*.m4s`
5. proxies that resource to Home Assistant's own local HLS endpoint.

Relative HLS references keep the browser inside the Mini App proxy hierarchy,
so the underlying `/api/hls/<token>/...` capability is never serialized to
the WebView.

The media grant expires with the Mini App session. Removing a user from the
allowlist or changing the configured bot ID also prevents further proxy
requests from that session.

Ordinary labelled surveillance cameras are excluded from the Comelit entrance
media manager. Their fast live view path is:

```text
camera.stream_source()
-> Home Assistant Camera object
-> HA-managed go2rtc already running inside Home Assistant
-> restricted same-origin Comelit MSE/WSS proxy
-> Telegram Mini App video element
```

The browser endpoint is:

```text
GET /api/comelit/miniapp/camera/{entity_id}/mse
```

It is an authenticated Mini App WebSocket endpoint. The browser may send only
the closed MSE negotiation command
`{"type":"mse","value":"<bounded codec list>"}`. It never receives the camera
stream source, go2rtc base URL, go2rtc management API, internal upstream URL,
credentials, or Home Assistant HLS capability token. Upstream free-text
messages are not relayed blindly; only the bounded MSE MIME response and binary
fMP4 chunks can cross back to the WebView.

Comelit obtains the ordinary camera source only through the public Home
Assistant camera contract:

```text
await camera.stream_source()
```

For Mini App MSE, Comelit registers the validated resolved camera source directly
in the HA-managed go2rtc instance. For Home Assistant `generic` RTSP cameras,
the internal source adds `backchannel=0` so go2rtc skips its default ONVIF
backchannel DESCRIBE attempt. Ordinary surveillance viewing does not require a
camera backchannel, and avoiding that first probe prevents a failed/unsupported
backchannel request from consuming a full RTSP response timeout before go2rtc
reconnects for normal receive-only viewing. The direct source remains entirely
server-side and is never exposed to the browser. Home Assistant's own WebRTC
provider is unchanged and continues to use its native Generic Camera
compatibility behavior on WebRTC fallback.

Credentials remain owned by the original Home Assistant camera integration.
Comelit does not add options-flow URL/login/password fields, does not duplicate
credentials into the ConfigEntry, and does not persist the resolved source. The
resolved source and any internal `ffmpeg:` wrapper exist only long enough to
register a viewer-scoped stream in HA-managed go2rtc.

The internal go2rtc stream name is opaque and namespaced:

```text
comelit_miniapp_<sha256(entity_id)[:16]>
```

This avoids collision with Home Assistant's own `camera.entity_id` go2rtc
stream names and does not contain URLs, credentials, or entity-derived secrets.
The server process refcounts viewers per ordinary camera: the first viewer
registers the source with go2rtc, concurrent viewers reuse the same producer,
and the last release unregisters the Mini App stream in a `finally` cleanup
path.

There is no standalone Comelit application server, Docker container, add-on,
VM, or separate go2rtc instance in this path.

The ordinary-camera client fallback chain is:

```text
MSE -> WebRTC -> HLS
```

The success criterion for MSE and WebRTC is the first decoded/rendered video
frame, not WebSocket open, MIME negotiation, SDP answer, or remote-track
announcement.

The Mini App host provides a small `picture-entity` compatibility element
using an HTML5 `video` element.

Playback is capability-driven. The integration bundles pinned `hls.js 1.7.3`
under the existing same-origin Comelit frontend path. Telegram Desktop / Android
WebViews that expose MediaSource use hls.js; native HLS remains the fallback for
platforms such as Safari/iOS. No third-party JavaScript is fetched at runtime.

The hls.js instance is destroyed when the viewer is removed. Fatal playback
errors stop that viewer and are surfaced to the user instead of automatically
reopening the Comelit camera session.

## 10. Home Assistant options

The Comelit Options Flow contains:

```text
Enable Telegram Mini App
Telegram bot ID
Allowed Telegram user IDs
Home Assistant camera label
```

No Telegram bot token and no Home Assistant token are stored.

The Mini App route is fail-closed until:

- Mini App is enabled;
- bot ID is valid;
- at least one allowed Telegram user ID is configured.

## 11. External HTTPS

Telegram still requires the Mini App URL to be reachable by the Telegram
WebView over HTTPS in production.

The target URL is the Home Assistant URL itself, for example:

```text
https://<external-home-assistant-host>/api/comelit/miniapp
```

The external HTTPS mechanism is an installation concern (for example Home
Assistant Cloud or a reverse proxy), not a separate Comelit application
runtime.

## 12. Deployment boundary

Repository implementation does not by itself:

- enable the Mini App option;
- configure Telegram BotFather;
- publish or change an external Home Assistant URL;
- restart production Home Assistant;
- invoke Door/Gate;
- open a production camera session.

Those remain explicit deployment and acceptance steps.


## Surveillance live view: WebCodecs primary with legacy HA fallbacks

Ordinary Home Assistant surveillance cameras remain a separate lifecycle domain
from the Comelit entrance camera, but the normal Telegram Mini App viewer now
reuses the already live-validated direct WebCodecs transport as its primary
playback path.

Primary path:

```text
Telegram Mini App
  -> authenticated /api/comelit/miniapp/camera/{entity_id}/webcodecs
  -> camera.stream_source()
  -> PyAV H.264 demux/repackaging only
  -> bounded Annex-B WSS protocol v2
  -> VideoDecoder
  -> canvas
```

The resolved camera source remains server-side. The browser never receives the
RTSP URL, source credentials, Home Assistant stream capability, or go2rtc
management access. This path does not decode, encode, scale, filter, remux to
fMP4, or otherwise transcode video on Home Assistant.

The production viewer is embedded and auto-starts only after the user enters
«Видеонаблюдение» or explicitly selects an ordinary camera. Leaving the tab
disconnects the viewer and releases the RTSP/PyAV source. There is no camera
preload.

The server-side ordinary WebCodecs session is bounded to 600 seconds. The
diagnostic canary remains client-bounded to 60 seconds. For embedded ordinary
viewing, a server duration limit or another terminal source/decoder/WSS failure
disconnects the primary viewer and mounts the existing legacy viewer.

Legacy fallback order remains:

```text
MSE -> WebRTC -> HLS
```

The MSE path still resolves `camera.stream_source()` server-side, registers an
opaque stream with Home Assistant-managed go2rtc, and proxies only the bounded
MSE protocol. If MSE fails, the legacy viewer may use Home Assistant's
registered WebRTC provider and finally the existing session-bound HLS proxy.
These paths are retained as fallbacks rather than removed.

Periodic Home Assistant state refreshes and semantically unchanged card renders
must preserve the connected embedded WebCodecs node. Selecting another camera,
leaving the surveillance tab, explicit card reconfiguration, or terminal
fallback may replace it.

### Entrance preview and incoming calls

An ordinary Entrance preview opens through the manager's existing admission
and 600-second lifetime. An explicit fresh compact Mini App opening can admit
one ordinary preview; background, retained-page focus, or automatic Ring
cannot re-arm an idle preview. Explicit navigation in the legacy explicit-view
presentation from the intercom tab can park
the current preview owner for 60 seconds. The canvas stops showing frames
during navigation. Once park settles, the browser detaches the viewer. A new
click can join a live park before releasing its lease. After expiry a new
click can make a cold open under normal admission. When leaving the intercom
tab during attached viewing, the card includes the current event ID in the
authenticated park request and closes the WSS after the request settles. The
backend can keep the existing attached owner warm for up to 60 seconds if
the viewer holds a lease at admission. Repeat park requests preserve expiry.

A new Ring focuses the intercom tab once and closes the previous viewing
intent. A compact Mini App may attach the current Entrance video automatically
when the associated native attached media is ready; the legacy explicit-view
presentation uses a click. In either case the intent is bound to the call
event ID and camera entity, never a new idle preview. A terminal
call or viewer, changed call identity or panel, revoked readiness, navigation,
disconnect or reload closes the WSS and clears its canvas. In the background,
the canvas stays blank. A fresh state read after resume must confirm the same
call, viewer and socket before frames can be shown again.

The WSS command with an event ID can only join that active call. The handler
rechecks the call and the same native owner after registry waits and during
acquire and RTP activation. Cleanup is scoped to the captured owner. Each
viewer releases its own refcount and sink. The independent camera and Ring
recording leases retain ownership of their work. The specialised attached HLS
viewer, heartbeat and HA Stream provider have been removed.

### Historical attached HLS evidence

TEST1 on release 1.7.32b1 proved why that ordering matters. A real inbound Ring
created exactly one upstream Comelit media transport and the main attached HA
path was healthy: Telegram snapshots were delivered and a 25.807 s MP4
recording completed. The separate Mini App HLS resource still showed no first
frame because it was a late RTP subscriber. The initial SPS/PPS STAP-A packet
and the FU-A fragmented IDR access unit had already passed before the Mini App
HA Stream bound its port, leaving only undecodable P-fragments for that sink.
The recovery cache therefore stores a bounded per-sink bootstrap and closes
fragmented H.264 access units on the RTP marker bit, not on a single FU-A
packet.

## 12.1 WebCodecs transport and diagnostic tab

Status: live-validated for ordinary H.264 surveillance cameras and for the
Comelit Entrance path. Routing, framing, bounded cleanup, and browser behavior
also remain covered by offline tests.

The Mini App can additionally expose a third diagnostic tab, `WebCodecs`, by
passing the explicit shared card flag:

```text
webcodecs.enabled === true
```

The flag is passed only by `custom_components/comelit/frontend/miniapp/host.js`.
Default Lovelace usage does not render the diagnostic tab or panel. The normal
Mini App two-tab surface separately opts ordinary surveillance into embedded
WebCodecs primary playback with `webcodecs.surveillance_primary=true`.
Opening the diagnostic tab does not open a camera. Its only start action is the
explicit Russian UI button `Запустить тест`. The diagnostic tab lists
surveillance cameras.

The Telegram and HA card handshake paths are:

```text
GET /api/comelit/miniapp/camera/{entity_id}/webcodecs
GET /api/comelit/entrance/{entity_id}/webcodecs
```

The HA route accepts only the registered Entrance camera after same-origin and
HA read-permission checks. The browser requests a ten-second signature via
`auth/sign_path` for the handshake. The authenticated POST on the same path
uses the same origin and permission checks. With no event it parks an ordinary
preview. With the current event it can park the actively viewed attached owner.
Telegram reuses the integration-owned Mini App session cookie. Missing, invalid, or
expired sessions are rejected before WebSocket upgrade with `403`, never raised
`401`. Before upgrade, the view also requires a `camera.*` entity and resolves
the camera through the surveillance or Entrance guard for its client. Closed JSON errors use
`409` and one of:

```text
camera_not_allowed
intercom_camera_not_allowed
camera_unavailable
```

After upgrade the browser may send exactly one start command:

```json
{"type":"webcodecs","value":"h264"}
```

Only Entrance may add the bounded `event_id` field. With that field the server
joins the matching attached owner. Without it Entrance uses ordinary preview
admission. Missing or invalid start commands close with
`invalid_webcodecs_command`. Ordinary surveillance resolves its source using
`await camera.stream_source()` after the start command. All sources remain
server-side.

The first implementation uses lazy PyAV (`av`) as an in-process demuxer. This
is coupled to the existing Home Assistant `stream` dependency declared in the
Comelit manifest. The adapter demuxes H.264 packets only; it does not perform
video decode, encode, re-encode, scaling, filtering, container muxing, or
transcoding. If `av` is unavailable or opening fails, the WebSocket returns the
closed error `source_dependency_missing` or `source_open_failed` without
breaking Home Assistant startup.

The server converts H.264 access units to Annex-B. Existing Annex-B start codes
are preserved, 4-byte AVCC length prefixes are repackaged, and
`AVCDecoderConfigurationRecord` extradata is parsed for SPS/PPS. Every keyframe
access unit is sent with SPS/PPS prepended when they are not already present.
The server derives `avc1.PPCCLL` from SPS bytes and sends it in the closed
`hello` message; the codec string is not hardcoded. The same `hello` message
includes `zero_transcode: true`, asserted server-side because this adapter only
copies H.264 access units and has no decode, encode, re-encode, mux, scale, or
transcode branch.

Each binary WebSocket message is one explicitly framed access unit:

```text
36-byte big-endian header + H.264 Annex-B payload
```

Header fields are version, flags, reserved, sequence, media PTS in microseconds,
source elapsed microseconds, send elapsed microseconds, and payload length. Malformed version, flags, reserved bits, truncation, length
mismatch, or payloads larger than `WEBCODECS_MAX_UNIT_BYTES` are rejected by
pure helpers and covered by offline tests.

The path is bounded:

```text
WEBCODECS_MAX_UNIT_BYTES=1048576
WEBCODECS_MAX_QUEUE_UNITS=48
WEBCODECS_MAX_QUEUE_BYTES=3145728
WEBCODECS_MAX_SESSION_SECONDS=600
WEBCODECS_MAX_SESSIONS=4
```

At most one active WebCodecs session is allowed per camera entity, with a small
global cap. Queue overflow sends `backlog_exceeded` and closes. The unit bound
absorbs short event-loop stalls; the byte bound remains the memory cap. The
first version has no frame drop policy because arbitrary delta-frame dropping
breaks H.264 GOP dependencies. GOP-aware dropping is explicitly deferred.

Cleanup is idempotent and runs from the view `finally` path for source EOF,
source open failure, duration expiry, backlog overflow, WebSocket close, and
task cancellation. Each H.264 packet source owns one PyAV worker thread; `av.open`,
`container.demux()` iteration, packet-to-plain-value copying, and
`container.close()` for that input container all run on that owner thread in FIFO
order. Cancelling the async producer therefore cannot make the event-loop thread
close an `InputContainer` while PyAV/FFmpeg is still inside a blocking read. The
view still calls `aclose()`, but `aclose()` only queues the owner-thread close and
waits a bounded interval for the worker to finish; owner completion is delivered
to the event loop with `loop.call_soon_threadsafe()` without allocating per-source
wake file descriptors.
If a read remains blocked past the bound, control returns to the event loop and
the queued close is still performed later by the same daemon owner thread after
the bounded PyAV read timeout unblocks. The daemon owner thread is an explicit
limitation accepted here because PyAV open/read calls use the 5.0 second timeout
bound and teardown does not rely on process shutdown for normal cleanup.

The close path itself must not depend on anything that can wait indefinitely.
The receive side is the authority for a viewer that left: once the terminal
frame arrives, a local close signal refuses every later send even while the
HTTP stack still reports the socket as open, and every `send_json`/`send_bytes`
is bounded by `WEBCODECS_SEND_TIMEOUT_SECONDS`. A send that makes no progress
for that interval is treated as `client_close`, because a viewer that cannot
drain its bounded backlog is gone. The `finally` path then cancels the
producer, releases the media lease, and only afterwards joins the producer with
`WEBCODECS_CLOSE_JOIN_SECONDS`; a PyAV owner close that outlives that budget is
reported by `COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN phase=source_join_timeout`
instead of delaying the release. Upstream ownership is never declared released
by the absence of a viewer: only `ComelitMediaSessionManager.async_release()`
confirms the teardown, and while it is still running the channel stays busy and
a second owner is refused.

MSE, WebRTC and HLS fallback apply to ordinary surveillance only.
Entrance terminal events close its viewer. WebCodecs has no Door or Gate
service access.

Closed, bounded log lines use:

```text
COMELIT_MINIAPP_WEBCODECS ...
COMELIT_MINIAPP_WEBCODECS_SUMMARY ...
COMELIT_MINIAPP_WEBCODECS_CLOSE_TEARDOWN ...
```

They include entity id, fixed event/reason enums, elapsed milliseconds, access
unit counts, keyframe counts, byte counts, and error counts. They never include
URLs, hosts, ports, usernames, passwords, cookies, tokens, Telegram `initData`,
or camera source strings.

## 13. Mini App player diagnostics

The Mini App can report bounded player milestones for an authorized camera
viewer:

```text
POST /api/comelit/miniapp/camera/{entity_id}/diagnostics
```

The endpoint uses the same integration-owned Mini App session cookie as the
stream and WebRTC camera endpoints. It also requires
`X-Comelit-MiniApp-Request: 1` and rejects entities outside the controller's
allowed camera set. Session failure remains `403`, not raised `401`.

The accepted event enum is:

```text
config, offer, answer, track, ice, rtp, first_frame,
first_moving_frame, mse_connect, mse_ready, mse_first_chunk,
mse_first_frame, mse_error, mse_fallback, fallback, hls_manifest,
hls_play, hls_state, hls_first_frame, hls_seek, hls_error, hls_blocked
```

Payload fields are closed and optional except `event`:

```text
event      fixed enum above
elapsed_ms integer 0..600000
stage_ms   integer 0..600000
state      fixed player-state enum or null
reason     fixed fallback-reason enum, or fixed HLS-error enum for hls_error
counters   up to 16 integer counters, keys matching ^[a-z][a-z0-9_]{0,39}$
```

Fallback reasons are:

```text
stats_deadline_checking, stats_deadline_other, ice_failed,
connection_failed, websocket_error, websocket_closed, offer_error,
answer_error, candidate_error, no_rtcpeerconnection, session_expired,
navigate, no_mediasource, mse_ws_error, mse_ws_closed,
mse_negotiation_failed, mse_unsupported_codec, mse_first_chunk_timeout,
mse_first_frame_timeout, mse_append_error, go2rtc_unavailable,
go2rtc_incompatible, go2rtc_http_error, go2rtc_ws_error,
stream_source_unavailable, invalid_mse_command, mse_registry_full
```

The diagnostics module has no free-text field. Unknown keys, unknown enum
values, nested structures, strings in counters, oversized integers, more than
16 counters, non-dict JSON, and bodies larger than 2048 bytes are rejected with
`{"error": "invalid_diagnostics_event"}`. Rejected content is never echoed.

The serializer has a defensive redaction guard and refuses to serialize values
matching:

```text
(?i)(sdp|a=candidate|\d{1,3}(\.\d{1,3}){3}|https?://|wss?://|rtsp://|bearer|cookie|initdata|token|ice-ufrag|ice-pwd|v=0|o=-|m=audio|m=video|hash=|signature|candidate:)
```

The browser reports only enums and integers. MSE diagnostics report bounded
milestones, fallback reasons, chunk counts, byte counts, queue length and
buffer length. WebRTC candidate diagnostics count
candidate types and transports from `getStats()` reports (`host`, `srflx`,
`relay`, `udp`, `tcp`) plus candidate-pair states, nomination counts, selected
pair counters, ICE gathering state, inbound RTP bytes and decoded-frame counts.
It never reads or posts ICE candidate strings, SDP, IP addresses, URLs,
cookies, `initData`, Telegram user data, RTSP URLs, go2rtc URLs, credentials,
or media bytes.

Accepted diagnostics are rate limited server-side using constants from
`custom_components/comelit/miniapp/diagnostics.py`:

```text
MAX_EVENTS_PER_SESSION = 160
MAX_EVENTS_PER_SESSION_ENTITY = 80
MAX_RATE_LIMIT_SESSIONS = 128
MAX_RATE_LIMIT_ENTITIES_PER_SESSION = 8
```

The limits allow a normal client playback attempt, which is already capped at
60 posted events, while bounding Home Assistant log volume and limiter memory.
Expired session buckets are pruned, and overflow returns:

```text
HTTP 429 {"error": "diagnostics_rate_limited"}
```

Accepted events produce exactly one Home Assistant log line:

```text
COMELIT_MINIAPP_DIAG entity=<entity> event=<event> elapsed_ms=<n> stage_ms=<n> state=<s|-> reason=<r|-> counters=<k=v,...|->
```

The summary helper uses the same closed format with:

```text
COMELIT_MINIAPP_DIAG_SUMMARY
```

Operators can retrieve a real Mini App session trace from the Home Assistant
log stream exposed by the SSH gateway by filtering for:

```text
COMELIT_MINIAPP_DIAG
COMELIT_MINIAPP_DIAG_SUMMARY
```

## 14. Shared compact Mini App and wall-panel host

Telegram and the paired wall-panel use the same HTML, `host.js`, shared
Comelit Card, WebCodecs viewer and media endpoints. A host adapter owns
authenticate, refresh, visibility/resume and close; `host=panel` selects the
paired-browser host without Telegram SDK, but is not an authentication
credential. HA Card retains its native HA credentials and explicit-view
presentation; the Telegram diagnostics UI retains its explicit diagnostic
start.

- `POST /api/comelit/miniapp/panel/session` performs one-time pairing or refresh from a valid HttpOnly device credential. The stored verifier is bound to the current HA options generation. Working-session duration, active media lease deadlines and one-shot Door nonce remain independent.
- `POST /api/comelit/miniapp/panel/mute` accepts a matching ringing event ID from an authorized panel session and emits only `comelit_panel_mute`; it does not change call state or authorize Answer.
- `POST /api/comelit/miniapp/panel/home` accepts an empty object only from an authorized panel session in authoritative idle with no active event ID. It emits `comelit_panel_home` carrying `idle_since`. It does not choose an external application or execute device control; the installation may consume this event only while the matching idle epoch and displayed page remain current.
- Common HTTP/WSS paths verify session type and current privileges, maintain camera allowlist and server-side source resolution. Marker, origin/fetch metadata, Strict cookies and Door nonce continue to constrain browser commands; the HA WebCodecs path still checks signed URL and user permissions.
- The compact presentation controls are common to Telegram and wall-panel. Viewport aspect ratio selects horizontal controls below video in portrait or side controls in square/landscape (including the square override). Resize or orientation changes restyle the same connected viewer, not a second media session. Presentation is not an authority flag: panel credentials and its audio compatibility path remain separately scoped.
- The compact host permits one ordinary entrance preview for a fresh authorized foreground explicit launch or pairing. A retained panel page from an automatic Ring or a resumed/rotated client cannot create a new idle preview or rearm microphone TX. Ring attaches only the current native call. Explicit Answer gates speaker/mic preparation behind authoritative call transition and mic claim, while the independent microphone and speaker controls retain their explicit permissions; Telegram phone-off keeps its one-shot scoped app-exit operation. Panel launcher return is a separate idle event path.
- The compact Mini App entrance viewer opts into independent audio/control and video presentation on the existing authenticated WebSocket (`av_independent=1`). Only a server-confirmed `intercom_media_ready` with the admitted capability can enable this behavior. An incoming call still requires the same current native owner, attached media/SDP and authorized viewer lease before Answer is enabled; it does not wait for a decoded video frame. Explicit Answer acknowledgement, current call phase and microphone binding/claim remain required. Audio receive and microphone controls are governed by their own capabilities, not the decoder.
- In this mode, a video-only startup/decode/source failure can display an unavailable image while audio and call controls remain on the same lease. `video_pause` stops sending pictures; `video_retry` is an explicit request to resume at a new valid random-access picture or retry a safely retired local video reader. Retry carries a monotonic per-socket generation; the client waits for the matching ordered `video_retry_ready` before admitting resumed video. A compatible owner-scoped IDR seed may be sent to a paired legacy panel for a recovery picture (never displayed). Failed local video-reader restarts are bounded; neither command requests a new native OPEN, autoanswers, acquires a second lease or resets the absolute lifetime. Actual transport, owner, session/authentication loss, malformed protocol and call terminals still close or revoke the session. This is not a guarantee of speech quality on an entirely disconnected or congested network. HA Card, surveillance and diagnostic sessions keep their existing behavior.
- HA-native installation automations, the device launcher, remote-control mechanism, ringtone and all local credentials are external to universal Comelit. The browser does not hardcode a launcher package or arbitrary navigation target. Preserve authoritative event correlation, bounded queue/timeout, physical-action one-shot semantics, and existing recording and notification delivery. A specific old HA package example is no longer shipped; installed copies and secrets are not modified by the integration.

Setup, generic launcher/event contract and acceptance limits: [wall-panel host](panelpro-setup.md).

## Shared Entrance viewers in preview and Ring

The entrance now admits up to three distinct authenticated general viewers
(Telegram or signed HA WebCodecs) and one paired PanelPRO in **either** native
mode. These are viewer slots, not doorphone connections. Ordinary labeled
surveillance retains its original admission policy.

- A fresh explicit idle preview starts the existing persistent-listener preview
  reservation once. Subsequent viewers join the exact active owner via the
  media manager's refcount; no additional native OPEN is sent. The camera's
  scoped `media_preview_joinable` attribute proves the current native owner
  and usable preview transport; an active/unknown/stopping state alone is not
  admission. Each client owns only its WebSocket, decoder, audio subscription,
  and local sink.
- The same registry, source reader, receiver-proved slot activation, H.264
  recovery shim and bounded output retirement are used for both modes.
  Preview uses dedicated receive-only loopback video slots 18699–18999;
  Ring retains 18099/18399/18499/18599. Their distinct local HA primary SDP
  and audio receive paths are preserved. A viewer does not bind HA's
  primary receive socket or change recorder ownership.
- Different user/panel identities receive independent slots; same-principal
  duplicates and a fifth viewer are refused. A closing slot is quarantined
  until its sink and reader are actually retired. One viewer leaving never
  ends another viewer's preview or Ring. Preview ends when its last
  authoritative ref (including any HA consumer or bounded park) ends.
- The native call/preview boundary remains authoritative. A Ring revokes the
  preview, its viewers retire, and the authenticated viewers join the
  attributed Ring source by event ID. The registry refuses concurrent
  preview and Ring generations for the entrance. No fake event ID,
  auto-answer, auto-microphone, door command, or new upstream transport is
  introduced. In idle preview, the native microphone claim still belongs
  to one explicit WebSocket at a time; Ring still requires one explicit
  Answer principal, and only that principal can control the conversation.
- The hardware, launcher, HomeAI Telegram notification and recording
  configurations are unchanged. Physical multi-view preview and Ring
  acceptance remain separate from loopback qualification.

Frontend static URLs include a deterministic content revision of the packaged
frontend tree in addition to the manifest version. This prevents a WebView
from reusing the previous JS/CSS after candidate installations with the same
manifest version. The HTML and state responses retain no-store semantics. A compatibility
alias at the canonical manifest-version path serves the same static directory
for the paired PanelPRO host. Existing native clients intercept host.js and
webcodecs.js at their exact query-free URLs, while the remotely served card,
stylesheet and HLS asset receive the content revision query. This retains
native audio interception and avoids a second frontend or transport.
