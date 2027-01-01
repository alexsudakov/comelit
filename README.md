# Comelit for Home Assistant

Custom Home Assistant integration for Comelit ViP.

Current target architecture is direct Home Assistant integration: Home Assistant owns the persistent Comelit P2P session, receives incoming ring events, exposes protected Door/Gate control, and owns the on-demand intercom camera lifecycle. CT120/Hermes is retained only for development and remote validation support; it is not part of the production runtime path.

## Installation and updates

The integration is intended to be installed and updated through HACS as a custom repository. All runtime files required by Home Assistant, including the native helper and its bundled runtime libraries, live under `custom_components/comelit/`.

Repository: `alexsudakov/comelit`  
Category: Integration

Release **1.10.0** is the current stable release: responsive Telegram and paired wall-panel Mini Apps, independent audio/video controls, shared entrance preview and Ring fanout, consolidated media lifetime handling, and optional extended visitor-audio recording. See [release notes and known limitations](docs/releases/1.10.0.md). The previous stable rollback target is **1.9.1**.

Release **1.9.1** adds incoming-call Answer, full-duplex audio with explicit microphone control, and confirmed call completion from the Telegram Mini App. See [release notes](docs/releases/1.9.1.md) for changes and validation limits.

Prerelease **1.10.0b21** separates audio and call controls from recoverable failures of entrance video in the compact Mini App. Once the same native media lease is admitted, Answer and audio need not wait for a decoded frame. Explicit video retry preserves the audio/control lease. [Release notes](docs/releases/1.10.0b21.md).

Prerelease **1.10.0b20** unifies the compact Telegram and paired-browser Mini App layout, adapts the controls to screen aspect ratio, and preserves separate host authentication and audio profiles. See [release notes](docs/releases/1.10.0b20.md). Physical acceptance remains pending.

Prerelease **1.10.0b18** adds a separate explicit full-clip visitor-audio opt-in (up to 30 seconds; existing 20-second consent unchanged). It aligns AAC duration to the actual Ring video and validates every H.264 packet, codec configuration and timing before replacement. Source-decoder and RTP sequence-hole counters distinguish upstream corruption from mux changes; no video reconstruction or new upstream session. [Release notes](docs/releases/1.10.0b18.md).

Prerelease **1.10.0b17** optionally adds visitor-side AAC audio to the existing 20-second physical Ring MP4, preserving H.264 and the existing recording-complete event and Telegram delivery. The recording-audio option defaults to off and must be explicitly enabled by an owner who authorizes it. No automatic Answer, microphone/TX recording, new upstream session, or preview audio recording. See [release notes](docs/releases/1.10.0b17.md).

Prerelease **1.10.0b16** retains the dedicated PanelPRO surveillance view from b15 and shows a connection status, a browser-required muted Play action, or an actionable unavailable-camera message instead of an indefinite black legacy video. The existing camera allowlist, WebCodecs and MSE/WebRTC/HLS playback chain are unchanged; b14 entrance video and duplex Answer remain unchanged. See [release notes](docs/releases/1.10.0b16.md) and [PanelPRO setup](docs/panelpro-setup.md). Physical call, door and surveillance-source playback acceptance remain pending. **1.9.1** remains the stable rollback target.

The [wall-panel setup and host contract](docs/panelpro-setup.md) describes the
paired-browser mode independently of any specific device application. Local
launcher/remote-control credentials, ringtone and HA notification automations
belong to the installation; Comelit does not ship a configured private device
package.

After updating Comelit and restarting Home Assistant, fully reload every open
Home Assistant dashboard or app view and close and reopen any Telegram Mini App
before using Entrance. A client that stays open keeps running its old module
until reload. An older Lovelace card can still open Entrance over HLS through
the public Home Assistant camera stream during that window.

Comelit registers the Lovelace module automatically at
`/api/comelit/frontend/<manifest-version>-<content-revision>/comelit-card.js`. The canonical manifest-version alias is retained for compatible paired panel clients; do not register either path manually. Remove any
manually configured Comelit card resource, including unversioned paths and
previously versioned URLs, from Lovelace Resources or YAML resources before
reloading clients.
See the [frontend update steps](docs/custom-card-architecture.md#updating-the-frontend).

## Home Assistant Custom Card

Since 1.7.29, switching from an explicitly opened Entrance view to «Видеонаблюдение» disconnects the hidden browser video consumer instead of keeping a second WebCodecs decoder alive. A bounded 60-second server-side warm lease preserves fast return to the Entrance camera.

Once Comelit is set up, add the card to the dashboard. The preferred
configuration selects ordinary surveillance cameras with a Home Assistant label:

```yaml
type: custom:comelit-card
default_tab: surveillance
surveillance:
  label: <Home Assistant label id>
```

An explicit camera allowlist can be used instead:

```yaml
type: custom:comelit-card
default_tab: surveillance
surveillance:
  include:
    - camera.example_1
    - camera.example_2
```

The card deliberately does not discover every Home Assistant camera automatically. Ordinary surveillance cameras remain standard Home Assistant `camera.*` entities. Their source URLs and credentials are never passed into the card.

The surveillance viewer delegates playback to Home Assistant's built-in `picture-entity` card with `camera_view: live`. The card does not enable camera stream preload.

The intercom tab now supports an explicit entrance live view and semantic Entrance/Gate Door buttons.

The shared card uses WebCodecs/WSS for Entrance in Home Assistant and the
Mini App. The native HA Card requires an explicit click to open ordinary
Entrance video. In the compact Mini App a fresh authenticated user opening
can join the shared ordinary preview (or start it if idle); automatic Ring can join only its existing attached media. Up to three authorized general viewers plus one paired panel can share the same source, subject to transport availability. If WebCodecs is unavailable
or fails, the card closes the viewer. For Entrance, no video is preferable to
delayed HLS playback. This policy applies to the shared card. Surveillance,
recording, snapshots and public Home Assistant camera APIs retain their own paths.

During an incoming Entrance call, the viewer joins the current call only while
its attached media is ready. Ending the call, changing tabs, or closing the
viewer ends that viewing intent. Returning from the background requires a fresh
call-state check before frames are shown.

Leaving «Домофон» during ordinary Entrance preview can retain the existing
transport for up to 60 seconds. A new click can rejoin a live warm park, or
open a cold preview after it expires. The 600-second media limit still applies.

Ordinary surveillance viewers remain non-persistent: leaving «Видеонаблюдение» releases that hidden viewer so a standard RTSP/HLS camera is not kept alive unnecessarily.

Door buttons resolve the current Comelit button entities by stable unique id and invoke exactly one Home Assistant `button.press` per explicit user click. The card does not retry automatically and never claims that the physical door/gate opened merely because the service call completed.

The shared card supports explicit sound playback and microphone control for preview and answered calls. Incoming calls can be answered explicitly. Home Assistant Card retains its Hangup control; Telegram Mini App uses a single red phone-off control. Ordinary viewer close is not Hangup.

On a new authoritative `ringing` event, the card focuses the «Домофон» tab once and highlights the active panel. In the legacy Home Assistant Card and Mini App debug view, if the user then switches to «Видеонаблюдение», subsequent Home Assistant state updates do not force the tab back. The normal compact Mini App instead prevents switching to surveillance while the call is not idle.

## Telegram and wall-panel Mini App

The Telegram Mini App and paired wall-panel host use the same adaptive
compact interface and controls. On portrait viewports the call controls sit
below video; square and landscape viewports use side controls. Orientation
and viewport changes preserve the mounted viewer and media bindings. Panel
pairing, Telegram credentials, explicit Answer/microphone authority and host
closing semantics remain separate.
Once the server admits an authenticated entrance-media session, Answer and audio
controls need not wait for a decoded video frame. Recoverable video-only failures
leave the audio/control lease intact and permit an explicit in-session video
retry; actual session or transport loss remains terminal.

The Telegram Mini App is embedded directly in `custom_components/comelit` and
reuses the exact bundled `custom:comelit-card`; there is no second intercom UI
and no standalone gateway process.

Telegram `initData` is validated inside Home Assistant with Telegram's public
Ed25519 key plus the configured bot ID and Telegram user allowlist. The
integration then uses direct Home Assistant state/registry/service access, so no
Home Assistant Long-Lived Access Token is required.

Door/Gate retains the production one-shot contract: the browser can address only
semantic `entrance` / `gate` endpoints, each request requires a one-time
action nonce, and one accepted request maps to exactly one existing Comelit
`button.press` with no automatic retry.

Camera viewing uses direct WebCodecs/WSS as the primary Mini App transport
for both the Comelit entrance camera and ordinary allowlisted H.264 surveillance
cameras. Ordinary cameras resolve their existing Home Assistant
`Camera.stream_source()` server-side, demux/repackage H.264 without transcoding,
and send bounded Annex-B access units through the authenticated same-origin
WebSocket to `VideoDecoder`. On a bounded WebCodecs startup/runtime failure,
ordinary surveillance falls back to the existing MSE -> WebRTC -> HLS chain.
Entrance is WebCodecs-only. Mini App camera preload is disabled. Camera source URLs, credentials, raw go2rtc
management access, and Home Assistant HLS capability tokens are never exposed
to Telegram.

The diagnostic `WebCodecs` tab remains available only with
`webcodecs_debug=1`. It uses the same transport for controlled surveillance
canaries.

Architecture and deployment boundary: `docs/miniapp-architecture.md`.

## Current capabilities

- Direct Comelit cloud P2P bootstrap and persistent session
- Incoming `comelit_ring` Home Assistant events
- `sensor.comelit_call_state` authoritative current call state reconstructed from runtime evidence
- Scoped incoming call attribution and retransmission deduplication; ambiguous identity fails closed
- OAuth access-token refresh with refresh-token persistence in the Home Assistant config entry
- Entrance and Gate Door actions through `comelit.open_door`
- Standard Home Assistant button entities for Entrance and Gate
- `camera.comelit_entrance` live view with automatic on-demand media startup
- Camera live view reuses the already-active inbound Ring transaction when available
- One shared HA Stream for simultaneous Ring snapshot/recording and user live view
- Recording completion does not end a call; scoped call completion and active-viewer deferral are independent of recording
- Automatic live-view release through Home Assistant Stream/HLS consumer lifecycle
- Thumbnail/entity-picture requests do not start Comelit media
- Home Assistant stream preloading is forced off for the intercom camera
- Same-session periodic media refresh keeps entrance video alive beyond the historical 30–35 second cutoff
- Absolute media-session ceiling remains 600 seconds
- Bundled surveillance-first Home Assistant Custom Card
- Custom Card incoming-call focus and active-panel highlighting from `sensor.comelit_call_state`
- Custom Card explicit entrance live view and semantic Entrance/Gate Door buttons
- Current Ring -> Telegram automation is driven by `sensor.comelit_call_state`, not by the deprecated camera switch or a short local call timer

## Call-state lifecycle

The integration publishes `sensor.comelit_call_state` with stable unique id `comelit_call_state`.

Current emitted states are intentionally conservative:

```text
idle
ringing
answering
in_call
ending
error
```

The backend publishes `answering` and `in_call` from the scoped call lifecycle. Call completion requires confirmed terminal evidence; an uncertain result must not be presented as successful completion.

The sensor stores the active panel and event id as attributes. Incoming attached media is represented independently as `media_attached`; opening or closing video alone does not mean that the call ended.

Return to `idle` is driven by backend-confirmed scoped terminal evidence. The frontend does not infer call termination from a timer or from the age of the last `comelit_ring` event. The native runtime requests scoped completion at 120 seconds for an unattended call; an active attached viewer or applicable warm lease defers that request. Only matching peer RELEASE or confirmed scoped ACK can establish call terminal. The explicit Mini App red phone-off action can request completion only for its current authenticated attached call. It closes the app after confirmed completion and warns on an uncertain result without automatic retry. Normal viewer close, background, or network loss do not themselves acquire call-ending authority.

## Home Assistant Ring -> Telegram automation

The maintained Home Assistant package example is:

```text
examples/home-assistant/packages/comelit_ring_telegram_live.yaml
```

Its current lifecycle is event/state driven:

```text
comelit_ring
  -> wait for integration-owned comelit_snapshot_updated
  -> send one Telegram photo message
  -> keep editing that same message with new snapshots
  -> send the retained 20-second recording when comelit_recording_complete fires
  -> keep the interaction alive while sensor.comelit_call_state is ringing
  -> finish on backend-observed ringing -> idle for the same event_id
```

The 20-second recording duration is not a call timeout. The automation does not toggle
`switch.comelit_entrance_camera`, does not call `camera.snapshot`, and does not stop
attached Ring media on Ignore.

For an accepted Open callback during a real Ring, the current automation sends exactly
one `button.press` to `button.comelit_main_entrance_open_door`, matching the current
Custom Card Door path. It does not retry and does not claim physical opening. The
current `comelit.open_door` service remains fail-closed while
`attached_media_busy=true`, so it is not the current Telegram action surface during
an active attached Ring.

Full current contract and UI-migration notes:
`docs/ring-telegram-ha-automation-current.md`.

## Camera lifecycle

Normal use does not require a separate media switch:

```text
open camera.comelit_entrance
  -> acquire camera_view lease
  -> reuse inbound Ring media when present
     otherwise start one on-demand self-activation session
  -> HA Stream / HLS
  -> viewer becomes idle
  -> release camera_view lease
  -> media teardown when no other lease remains
  -> listener READY
```

`switch.comelit_entrance_camera` remains only as a disabled-by-default deprecated diagnostic fallback. Camera-owned automatic startup and automatic release have already been live-validated in HAOS, so current user flows and the maintained Telegram automation do not depend on it. Removal is a later compatibility cleanup.

## Safety contract

Door operations are one-shot. Automatic Door retry is not allowed. A protocol acknowledgement is never treated as proof that the physical door opened. The Custom Card and current Ring/Telegram automation use the standard Door button entity for one explicit user request. Entrance Door can use either the active attached physical-call transaction or the separately bootstrapped on-demand entrance-media transaction, depending on which component currently owns the Comelit connection. Gate remains fail-closed during separately bootstrapped on-demand media. Physical Door validation remains separate from protocol outcome.

Intercom media is on-demand only. Home Assistant startup, thumbnails and still-image polling must not open the camera session. Preview and attached media use the unified persistent transport with scoped ownership, admission and terminal proof; listener rotation/reconnect is independent of ordinary viewer close. Local transport recovery is not proof of remote release. A new viewer or lease never extends the absolute 600-second deadline.

Real inbound Ring media follows backend-confirmed scoped call/media terminal rather than the 20-second recording duration. Unattended calls have the native 120-second completion deadline with applicable viewer/warm-lease deferral; the absolute 600-second media ceiling remains. Gate actuation is implemented with the validated protocol profile. On 2026-10-03 the user explicitly invoked Gate on prerelease `1.7.32b1` and reported that the physical gate opened. This is a user-observed live outcome, not a controlled acceptance trace; protocol ACK/service completion remains distinct from physical proof, and one-shot/no-retry semantics remain unchanged. See `docs/gate-live-validation.md`.
