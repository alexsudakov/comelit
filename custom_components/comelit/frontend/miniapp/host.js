(() => {
  "use strict";

  const telegram = window.Telegram?.WebApp;
  const card = document.getElementById("comelitCard");
  const startupStatus = document.getElementById("startupStatus");
  const fatalError = document.getElementById("fatalError");
  const exitButton = document.getElementById("exitMiniApp");
  let exitInFlight = false;
  let exitAttempted = false;
  const webcodecsDebug =
    new URLSearchParams(window.location.search).get("webcodecs_debug") === "1";

  let bootstrap = null;
  let hass = null;
  let actionNonce = null;
  let refreshTimer = null;
  let refreshInFlight = 0;
  let stateReadGeneration = 0;
  const STATE_READ_TIMEOUT_MS = 8000;
  const MAX_DIAGNOSTICS_COUNTERS = 16;
  const MSE_NEGOTIATION_TIMEOUT_MS = 8000;
  const MSE_FIRST_CHUNK_TIMEOUT_MS = 8000;
  const MSE_FIRST_FRAME_TIMEOUT_MS = 8000;
  const MSE_LIVE_BACK_BUFFER_SECONDS = 30;
  const WEBRTC_COUNTER_PRIORITY = [
    "bytes_received",
    "frames_decoded",
    "ice_gathering_state",
    "pair_waiting",
    "pair_in_progress",
    "pair_succeeded",
    "pair_failed",
    "pair_nominated",
    "pair_selected",
    "selected_pair_succeeded",
    "selected_pair_nominated",
    "cand_host",
    "cand_srflx",
    "cand_relay",
    "cand_udp",
    "cand_tcp",
  ];
  const MSE_COUNTER_PRIORITY = [
    "chunks",
    "bytes",
    "queue",
    "buffered_count",
    "buffered_s",
    "ready_state",
  ];
  const HLS_COUNTER_PRIORITY = [
    "ready_state",
    "current_time_ms",
    "duration_ms",
    "buffered_count",
    "buffered_start_ms",
    "buffered_end_ms",
    "video_width",
    "video_height",
    "total_video_frames",
    "dropped_video_frames",
    "paused",
    "ended",
    "network_state",
    "seekable_count",
    "buffered_s",
    "seekable_s",
    "live_latency_s",
    "fatal",
  ];

  // The shared comelit-card mounts this viewer inside its Shadow DOM.
  // Page-level styles.css cannot style descendants across that boundary.
  const VIEWER_STYLES = `
    :host { display: block; min-width: 0; max-width: 100%; }
    * { box-sizing: border-box; }
    .miniapp-video-shell {
      width: 100%; max-width: 100%; overflow: hidden;
      border-radius: 12px; background: #000;
    }
    .miniapp-video-stage {
      position: relative; width: 100%; max-width: 100%; min-width: 0;
      overflow: hidden; contain: layout paint size; background: #000;
    }
    .miniapp-video-shell.surveillance .miniapp-video-stage {
      height: clamp(180px, 34vh, 320px);
      height: clamp(180px, 34dvh, 320px);
    }
    .miniapp-video-shell.intercom .miniapp-video-stage {
      height: clamp(90px, 38vh, 520px);
    }
    .miniapp-video-shell.panel-surveillance,
    .miniapp-video-shell.panel-surveillance .miniapp-video-stage {
      width:100%; height:100%; min-height:0;
    }
    .miniapp-video {
      position: absolute; inset: 0; display: block;
      width: 100%; height: 100%; max-width: 100%; max-height: 100%;
      object-fit: contain; background: #000;
    }
    .panel-video-status {
      position:absolute; inset:0; display:flex; flex-direction:column; gap:12px;
      align-items:center; justify-content:center; padding:16px; text-align:center;
      color:#b7c5d5; font:15px/1.35 system-ui,sans-serif; background:#080e16;
      pointer-events:none;
    }
    .panel-video-status[hidden], .panel-video-status button[hidden] { display:none; }
    .panel-video-status button { min-width:44px; min-height:44px; padding:8px 16px;
      border:0; border-radius:12px; background:#354557; color:#f0f5fb;
      font:600 15px system-ui,sans-serif; pointer-events:auto; cursor:pointer; }
    :host([data-panel-surveillance]) .miniapp-video-error {
      height:100%; display:grid; place-items:center; text-align:center;
      background:#080e16; color:#b7c5d5; font:15px/1.35 system-ui,sans-serif;
    }
    .miniapp-video-label {
      padding: 8px 10px; background: var(--card-background-color, #fff);
      color: var(--primary-text-color, #111827);
    }
    .miniapp-video-error {
      padding: 16px; color: var(--error-color, #dc2626);
      background: var(--secondary-background-color, #f3f4f6);
    }
  `;

  if (!customElements.get("ha-card")) {
    customElements.define(
      "ha-card",
      class extends HTMLElement {
        connectedCallback() {
          this.style.display = "block";
        }
      },
    );
  }

  async function fetchJson(url, options = {}) {
    const response = await fetch(url, {
      credentials: "same-origin",
      ...options,
    });

    if (!response.ok) {
      let detail = "HTTP " + response.status;
      try {
        const body = await response.json();
        detail = body.error || body.detail || detail;
      } catch (_) {
        // Keep HTTP fallback.
      }
      const error = new Error(detail);
      error.status = response.status;
      throw error;
    }

    if (response.status === 204) {
      return null;
    }
    return response.json();
  }

  function isIntercomCameraEntity(entityId) {
    const entry = (bootstrap?.entity_registry || []).find(
      (candidate) => candidate.entity_id === entityId,
    );
    return (
      entry?.platform === "comelit" &&
      entry?.unique_id === "comelit_entrance_camera"
    );
  }

  class MiniAppPictureEntity extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({mode: "open"});
      this._config = null;
      this._hass = null;
      this._video = null;
      this._labelElement = null;
      this._displayName = "";
      this._hls = null;
      this._mse = null;
      this._peerConnection = null;
      this._websocket = null;
      this._remoteStream = null;
      this._pendingRemoteCandidates = [];
      this._pendingLocalCandidates = [];
      this._webrtcSessionReady = false;
      this._webrtcFallbackStarted = false;
      this._webrtcTrackSeen = false;
      this._webrtcTimer = null;
      this._webrtcStatsTimer = null;
      this._webrtcDiagnosticTimer = null;
      this._webrtcStartTime = null;
      this._firstFrameSeen = false;
      this._firstHlsFrameSeen = false;
      this._firstMovingFrameSeen = false;
      this._viewStartTime = null;
      this._playbackMode = null;
      this._failed = false;
      this._requestGeneration = 0;
      this._diagnostics = null;
      this._panelStatus = null;
      this._panelPlay = null;
      this._panelStartupTimer = null;
    }

    setConfig(config) {
      this._config = config;
      this._render();
    }

    set hass(value) {
      this._hass = value;
      this._render();
    }

    connectedCallback() {
      this._render();
    }

    disconnectedCallback() {
      this._clearPanelStartupTimer();
      this._logPanelFallback("disconnect");
      if (this._playbackMode === "webrtc" && !this._webrtcFallbackStarted) {
        this._reportDiagnostics("fallback", {reason: "navigate"});
      } else if (this._playbackMode === "mse") {
        this._reportDiagnostics("mse_fallback", {reason: "navigate"});
      }
      this._requestGeneration += 1;
      this._destroyPlayback();
      this._video = null;
      this._labelElement = null;
      this._panelStatus = this._panelPlay = null;
    }

    _clearPanelStartupTimer() {
      if (this._panelStartupTimer !== null) clearTimeout(this._panelStartupTimer);
      this._panelStartupTimer = null;
    }

    _logPanelFallback(reason) {
      if (!this._config?.comelit_wall_surveillance || !this._video) return;
      try {
        const stats = this._mediaMilestoneCounters(this._video);
        console.info(`COMELIT_PANEL_SURVEILLANCE_FALLBACK=${this._config.entity},${stats.total_video_frames ?? "n/a"},${stats.video_width ?? "n/a"},${stats.video_height ?? "n/a"},${reason}`);
      } catch (_) {
        // Diagnostic readback must never interfere with transport teardown.
      }
    }

    _setTransportLabel(transport) {
      if (this._panelStatus && String(transport || "").includes("нажмите Play")) {
        this._panelStatus.hidden = false;
        this._panelStatus.querySelector("span").textContent = "Для просмотра нажмите «Воспроизвести».";
        this._panelPlay.hidden = false;
      }
      if (!this._labelElement) {
        return;
      }
      this._labelElement.textContent = transport
        ? this._displayName + " · " + transport
        : this._displayName;
    }

    _destroyWebRTC() {
      if (this._webrtcTimer) {
        clearTimeout(this._webrtcTimer);
        this._webrtcTimer = null;
      }
      if (this._webrtcStatsTimer) {
        clearInterval(this._webrtcStatsTimer);
        this._webrtcStatsTimer = null;
      }
      if (this._webrtcDiagnosticTimer) {
        clearInterval(this._webrtcDiagnosticTimer);
        this._webrtcDiagnosticTimer = null;
      }
      this._webrtcStartTime = null;
      this._firstFrameSeen = false;
      this._firstMovingFrameSeen = false;

      const socket = this._websocket;
      this._websocket = null;
      if (socket && socket.readyState === WebSocket.OPEN) {
        try {
          socket.send(JSON.stringify({type: "close"}));
        } catch (_) {
          // Best-effort session close; closing the socket is authoritative.
        }
      }
      if (socket && socket.readyState < WebSocket.CLOSING) {
        socket.close();
      }

      if (this._peerConnection) {
        this._peerConnection.close();
        this._peerConnection = null;
      }

      if (this._remoteStream) {
        for (const track of this._remoteStream.getTracks()) {
          track.stop();
        }
        this._remoteStream = null;
      }
      this._pendingRemoteCandidates = [];
      this._pendingLocalCandidates = [];
      this._webrtcSessionReady = false;
      this._webrtcTrackSeen = false;

      if (this._video) {
        this._video.srcObject = null;
      }
    }

    _destroyMSE() {
      const mse = this._mse;
      this._mse = null;
      if (!mse) {
        return;
      }
      for (const timer of mse.timers) {
        clearTimeout(timer);
      }
      if (mse.sourceBuffer) {
        try {
          mse.sourceBuffer.removeEventListener("updateend", mse.onUpdateEnd);
          mse.sourceBuffer.removeEventListener("error", mse.onError);
        } catch (_) {
          // Best-effort cleanup.
        }
      }
      if (mse.socket && mse.socket.readyState === WebSocket.OPEN) {
        try {
          mse.socket.send(JSON.stringify({type: "close"}));
        } catch (_) {
          // Closing the socket is authoritative.
        }
      }
      if (mse.socket && mse.socket.readyState < WebSocket.CLOSING) {
        mse.socket.close();
      }
      if (mse.objectUrl) {
        URL.revokeObjectURL(mse.objectUrl);
      }
    }

    _destroyPlayback() {
      this._playbackMode = null;
      this._destroyMSE();
      this._destroyWebRTC();

      if (this._hls) {
        this._hls.destroy();
        this._hls = null;
      }
      if (this._video) {
        this._video.pause();
        this._video.srcObject = null;
        this._video.removeAttribute("src");
        this._video.load();
      }
    }

    _showPlaybackError(message) {
      if (this._config?.comelit_wall_surveillance) {
        this._clearPanelStartupTimer();
        this._logPanelFallback("unavailable");
        // Invalidate all pending fallback/manifest requests before teardown.
        this._requestGeneration += 1;
        this._panelStatus = this._panelPlay = null;
      }
      this._failed = true;
      this._destroyPlayback();
      this._video = null;
      const error = document.createElement("div");
      error.className = "miniapp-video-error";
      error.textContent = this._config?.comelit_wall_surveillance
        ? "Камера недоступна. Нажмите на её название, чтобы повторить." : message;
      this._replaceContent(error);
    }

    _replaceContent(content) {
      const style = document.createElement("style");
      style.textContent = VIEWER_STYLES;
      this.shadowRoot.replaceChildren(style, content);
    }

    _formatBytes(value) {
      const bytes = Number(value) || 0;
      if (bytes < 1024) {
        return bytes + " B";
      }
      if (bytes < 1024 * 1024) {
        return (bytes / 1024).toFixed(1) + " KiB";
      }
      return (bytes / (1024 * 1024)).toFixed(1) + " MiB";
    }

    _startDiagnostics(entityId, generation) {
      if (this._diagnostics?.queuedTimers) {
        for (const timer of this._diagnostics.queuedTimers) {
          clearTimeout(timer);
        }
      }
      this._diagnostics = {
        entityId,
        generation,
        start: performance.now(),
        stage: performance.now(),
        count: 0,
        lastAt: -Infinity,
        lastTriple: "",
        queuedTriples: new Set(),
        queuedTimers: new Set(),
        hlsMilestones: new Set(),
      };
    }

    _diagnosticElapsed() {
      const diagnostics = this._diagnostics;
      if (!diagnostics) {
        return {elapsed_ms: 0, stage_ms: 0};
      }
      const now = performance.now();
      const elapsed_ms = Math.max(0, Math.min(600000, Math.round(now - diagnostics.start)));
      const stage_ms = Math.max(0, Math.min(600000, Math.round(now - diagnostics.stage)));
      diagnostics.stage = now;
      return {elapsed_ms, stage_ms};
    }

    _reportDiagnostics(event, options = {}) {
      const diagnostics = this._diagnostics;
      if (
        !diagnostics ||
        diagnostics.generation !== this._requestGeneration ||
        diagnostics.count >= 60
      ) {
        return;
      }
      const limitedCounters = options.counters
        ? this._limitDiagnosticCounters(event, options.counters)
        : null;
      const counterFingerprint =
        limitedCounters && ["ice", "rtp"].includes(event)
          ? "|" + JSON.stringify(limitedCounters)
          : "";
      const triple =
        event +
        "|" +
        (options.state || "") +
        "|" +
        (options.reason || "") +
        counterFingerprint;
      const now = performance.now();
      if (triple === diagnostics.lastTriple) {
        return;
      }
      const immediate =
        (event === "fallback" || event === "mse_fallback") &&
        options.reason === "navigate";
      if (!immediate && diagnostics.count > 0 && now - diagnostics.lastAt < 250) {
        if (!diagnostics.queuedTriples.has(triple)) {
          const queuedEntityId = diagnostics.entityId;
          const queuedGeneration = diagnostics.generation;
          diagnostics.queuedTriples.add(triple);
          const timer = setTimeout(() => {
            diagnostics.queuedTimers.delete(timer);
            diagnostics.queuedTriples.delete(triple);
            if (
              !this._diagnostics ||
              this._diagnostics.entityId !== queuedEntityId ||
              this._diagnostics.generation !== queuedGeneration
            ) {
              return;
            }
            this._reportDiagnostics(event, options);
          }, Math.max(0, 250 - (now - diagnostics.lastAt)));
          diagnostics.queuedTimers.add(timer);
        }
        return;
      }
      diagnostics.count += 1;
      diagnostics.lastAt = now;
      diagnostics.lastTriple = triple;
      const timing = this._diagnosticElapsed();
      const payload = {
        event,
        elapsed_ms: timing.elapsed_ms,
        stage_ms: timing.stage_ms,
      };
      if (options.state) {
        payload.state = options.state;
      }
      if (options.reason) {
        payload.reason = options.reason;
      }
      if (limitedCounters) {
        payload.counters = limitedCounters;
      }
      fetch(
        "/api/comelit/miniapp/camera/" +
          encodeURIComponent(diagnostics.entityId) +
          "/diagnostics",
        {
          method: "POST",
          credentials: "same-origin",
          headers: {
            "Content-Type": "application/json",
            "X-Comelit-MiniApp-Request": "1",
          },
          body: JSON.stringify(payload),
        },
      ).catch(() => {});
    }

    _limitDiagnosticCounters(event, counters) {
      const priority = ["ice", "rtp"].includes(event)
        ? WEBRTC_COUNTER_PRIORITY
        : event.startsWith("mse_")
          ? MSE_COUNTER_PRIORITY
          : HLS_COUNTER_PRIORITY;
      const result = {};
      for (const key of priority) {
        if (Object.prototype.hasOwnProperty.call(counters, key)) {
          result[key] = counters[key];
        }
        if (Object.keys(result).length >= MAX_DIAGNOSTICS_COUNTERS) {
          return result;
        }
      }
      for (const key of Object.keys(counters).sort()) {
        if (!Object.prototype.hasOwnProperty.call(result, key)) {
          result[key] = counters[key];
        }
        if (Object.keys(result).length >= MAX_DIAGNOSTICS_COUNTERS) {
          break;
        }
      }
      return result;
    }

    _boundedCounter(value) {
      const number = Number(value);
      if (!Number.isFinite(number) || number <= 0) {
        return 0;
      }
      return Math.min(1000000, Math.round(number));
    }

    _videoCounters(video) {
      const duration = Number(video.duration);
      const counters = {
        paused: video.paused ? 1 : 0,
        ended: video.ended ? 1 : 0,
        ready_state: this._boundedCounter(video.readyState),
        network_state: this._boundedCounter(video.networkState),
        buffered_count: this._boundedCounter(video.buffered?.length || 0),
        seekable_count: this._boundedCounter(video.seekable?.length || 0),
      };
      let bufferedSeconds = 0;
      for (let index = 0; index < (video.buffered?.length || 0); index += 1) {
        bufferedSeconds += Math.max(0, video.buffered.end(index) - video.buffered.start(index));
      }
      let seekableSeconds = 0;
      for (let index = 0; index < (video.seekable?.length || 0); index += 1) {
        seekableSeconds += Math.max(0, video.seekable.end(index) - video.seekable.start(index));
      }
      counters.buffered_s = this._boundedCounter(bufferedSeconds);
      counters.seekable_s = this._boundedCounter(seekableSeconds);
      if (Number.isFinite(duration)) {
        counters.live_latency_s = this._boundedCounter(duration - Number(video.currentTime || 0));
      }
      return counters;
    }

    _mediaMilestoneCounters(video) {
      const counters = {
        ready_state: this._boundedCounter(video.readyState),
        buffered_count: this._boundedCounter(video.buffered?.length || 0),
        video_width: this._boundedCounter(video.videoWidth || 0),
        video_height: this._boundedCounter(video.videoHeight || 0),
      };
      const currentTime = Number(video.currentTime);
      if (Number.isFinite(currentTime)) {
        counters.current_time_ms = this._boundedCounter(currentTime * 1000);
      }
      const duration = Number(video.duration);
      if (Number.isFinite(duration)) {
        counters.duration_ms = this._boundedCounter(duration * 1000);
      }
      if (video.buffered?.length) {
        counters.buffered_start_ms = this._boundedCounter(video.buffered.start(0) * 1000);
        counters.buffered_end_ms = this._boundedCounter(
          video.buffered.end(video.buffered.length - 1) * 1000,
        );
      }
      if (typeof video.getVideoPlaybackQuality === "function") {
        const quality = video.getVideoPlaybackQuality();
        counters.total_video_frames = this._boundedCounter(quality?.totalVideoFrames || 0);
        counters.dropped_video_frames = this._boundedCounter(quality?.droppedVideoFrames || 0);
      }
      return counters;
    }

    _reportHlsMilestone(event, generation, video) {
      const diagnostics = this._diagnostics;
      if (
        !diagnostics ||
        diagnostics.generation !== generation ||
        generation !== this._requestGeneration ||
        !this.isConnected ||
        diagnostics.hlsMilestones.has(event)
      ) {
        return;
      }
      diagnostics.hlsMilestones.add(event);
      this._reportDiagnostics(event, {
        counters: video ? this._mediaMilestoneCounters(video) : undefined,
      });
    }

    _hlsErrorReason(data) {
      const allowed = new Set([
        "networkError",
        "mediaError",
        "muxError",
        "keySystemError",
        "otherError",
        "manifestLoadError",
        "manifestLoadTimeOut",
        "manifestParsingError",
        "levelLoadError",
        "levelLoadTimeOut",
        "fragLoadError",
        "fragLoadTimeOut",
        "bufferStalledError",
        "bufferSeekOverHole",
        "bufferNudgeOnStall",
        "internalException",
      ]);
      if (allowed.has(data?.details)) {
        return data.details;
      }
      if (allowed.has(data?.type)) {
        return data.type;
      }
      return data?.fatal ? "fatal" : "nonfatal";
    }

    _playErrorState(error) {
      const name = error?.name;
      if (
        [
          "NotAllowedError",
          "AbortError",
          "NotSupportedError",
          "NotReadableError",
          "SecurityError",
          "TypeError",
        ].includes(name)
      ) {
        return name;
      }
      return "rejected";
    }

    async _webrtcCounters(peer) {
      const counters = {
        bytes_received: 0,
        frames_decoded: 0,
        ice_gathering_state: this._iceGatheringStateCode(peer.iceGatheringState),
        pair_waiting: 0,
        pair_in_progress: 0,
        pair_succeeded: 0,
        pair_failed: 0,
        pair_nominated: 0,
        pair_selected: 0,
        selected_pair_succeeded: 0,
        selected_pair_nominated: 0,
      };
      const candidateTypes = new Set(["host", "srflx", "prflx", "relay"]);
      const protocols = new Set(["udp", "tcp"]);
      const pairStates = new Set([
        "waiting",
        "in-progress",
        "succeeded",
        "failed",
      ]);
      try {
        const stats = await peer.getStats();
        let selectedPairId = null;
        stats.forEach((report) => {
          if (
            report.type === "transport" &&
            typeof report.selectedCandidatePairId === "string" &&
            report.selectedCandidatePairId
          ) {
            selectedPairId = report.selectedCandidatePairId;
          }
        });
        stats.forEach((report) => {
          if (
            report.type === "inbound-rtp" &&
            (report.kind === "video" || report.mediaType === "video") &&
            !report.isRemote
          ) {
            counters.bytes_received += this._boundedCounter(report.bytesReceived || 0);
            counters.frames_decoded += this._boundedCounter(report.framesDecoded || 0);
          }
          if (
            (report.type === "local-candidate" ||
              report.type === "remote-candidate") &&
            candidateTypes.has(report.candidateType)
          ) {
            counters["cand_" + report.candidateType] =
              (counters["cand_" + report.candidateType] || 0) + 1;
            const protocol = String(report.protocol || "").toLowerCase();
            if (protocols.has(protocol)) {
              counters["cand_" + protocol] =
                (counters["cand_" + protocol] || 0) + 1;
            }
          }
          if (report.type === "candidate-pair") {
            const state = String(report.state || "");
            if (pairStates.has(state)) {
              const key = "pair_" + state.replace("-", "_");
              counters[key] = (counters[key] || 0) + 1;
            }
            if (report.nominated) {
              counters.pair_nominated += 1;
            }
            const selected =
              (selectedPairId && report.id === selectedPairId) ||
              report.selected === true;
            if (selected) {
              counters.pair_selected += 1;
              if (state === "succeeded") {
                counters.selected_pair_succeeded += 1;
              }
              if (report.nominated) {
                counters.selected_pair_nominated += 1;
              }
            }
          }
        });
      } catch (_) {
        // Keep diagnostics best-effort; playback timing remains authoritative.
      }
      counters.bytes_received = this._boundedCounter(counters.bytes_received);
      counters.frames_decoded = this._boundedCounter(counters.frames_decoded);
      return counters;
    }

    _iceGatheringStateCode(state) {
      if (state === "gathering") {
        return 1;
      }
      if (state === "complete") {
        return 2;
      }
      return 0;
    }

    _markFirstWebRTCFrame(generation) {
      if (
        this._firstFrameSeen ||
        generation !== this._requestGeneration ||
        this._playbackMode !== "webrtc" ||
        !this.isConnected
      ) {
        return;
      }
      this._firstFrameSeen = true;
      if (this._webrtcTimer) {
        clearTimeout(this._webrtcTimer);
        this._webrtcTimer = null;
      }
      if (this._webrtcStatsTimer) {
        clearInterval(this._webrtcStatsTimer);
        this._webrtcStatsTimer = null;
      }
      const elapsed = this._webrtcStartTime
        ? (performance.now() - this._webrtcStartTime) / 1000
        : 0;
      this._setTransportLabel(
        "WebRTC · первый кадр " + elapsed.toFixed(1) + " с",
      );
      this._reportDiagnostics("first_frame");
      const video = this._video;
      if (video && typeof video.requestVideoFrameCallback === "function") {
        video.requestVideoFrameCallback(() => {
          if (
            this._firstMovingFrameSeen ||
            generation !== this._requestGeneration ||
            this._playbackMode !== "webrtc" ||
            !this.isConnected
          ) {
            return;
          }
          this._firstMovingFrameSeen = true;
          this._reportDiagnostics("first_moving_frame");
        });
      }
    }

    _markFirstHlsFrame(generation) {
      if (
        this._firstHlsFrameSeen ||
        generation !== this._requestGeneration ||
        this._playbackMode !== "hls" ||
        !this.isConnected
      ) {
        return;
      }
      this._firstHlsFrameSeen = true;
      const elapsed = this._viewStartTime
        ? (performance.now() - this._viewStartTime) / 1000
        : 0;
      this._setTransportLabel("HLS · первый кадр " + elapsed.toFixed(1) + " с");
      this._reportDiagnostics("hls_first_frame", {
        counters: this._video ? this._mediaMilestoneCounters(this._video) : undefined,
      });
    }

    _watchWebRTCFirstFrame(peer, video, entityId, generation) {
      const mark = () => this._markFirstWebRTCFrame(generation);
      // The 5/8 second zero-RTP policy bounds the media wait after a remote
      // video track arrives. Signaling has its own independent 6000 ms timer.
      const mediaStartTime = performance.now();

      if (typeof video.requestVideoFrameCallback === "function") {
        video.requestVideoFrameCallback(() => mark());
      } else {
        video.addEventListener("loadeddata", mark, {once: true});
      }

      this._webrtcStatsTimer = setInterval(async () => {
        if (
          generation !== this._requestGeneration ||
          this._playbackMode !== "webrtc" ||
          !this.isConnected ||
          this._peerConnection !== peer ||
          this._firstFrameSeen
        ) {
          return;
        }

        const counters = await this._webrtcCounters(peer);
        const bytesReceived = counters.bytes_received;
        const framesDecoded = counters.frames_decoded;

        const mediaElapsed = Math.round(
          (performance.now() - mediaStartTime) / 1000,
        );
        const iceState = peer.iceConnectionState || "unknown";
        this._setTransportLabel(
          "WebRTC · ожидание кадра " +
            mediaElapsed +
            " с · ICE " +
            iceState +
            " · RTP " +
            this._formatBytes(bytesReceived) +
            " · decoded " +
            framesDecoded,
        );
        this._reportDiagnostics("rtp", {state: iceState, counters});

        if (
          bytesReceived === 0 &&
          (mediaElapsed >= 8 ||
            (mediaElapsed >= 5 &&
              ["new", "checking", "disconnected", "failed"].includes(iceState)))
        ) {
          this._setTransportLabel(
            "WebRTC · ICE " + iceState + " · fallback HLS",
          );
          this._fallbackToHls(
            entityId,
            generation,
            ["new", "checking", "disconnected", "failed"].includes(iceState)
              ? "stats_deadline_checking"
              : "stats_deadline_other",
          );
        }
      }, 1000);
    }

    _startWebRTCDiagnosticsSampler(peer, generation) {
      this._stopWebRTCDiagnosticsSampler();
      this._webrtcDiagnosticTimer = setInterval(async () => {
        if (
          generation !== this._requestGeneration ||
          this._playbackMode !== "webrtc" ||
          !this.isConnected ||
          this._peerConnection !== peer ||
          this._firstFrameSeen ||
          this._webrtcTrackSeen
        ) {
          return;
        }
        const counters = await this._webrtcCounters(peer);
        const state = peer.iceConnectionState || "unknown";
        this._reportDiagnostics("ice", {state, counters});
        this._reportDiagnostics("rtp", {state, counters});
      }, 1000);
    }

    _stopWebRTCDiagnosticsSampler() {
      if (this._webrtcDiagnosticTimer) {
        clearInterval(this._webrtcDiagnosticTimer);
        this._webrtcDiagnosticTimer = null;
      }
    }

    _mseSupported() {
      const MediaSourceClass = window.ManagedMediaSource || window.MediaSource;
      return MediaSourceClass &&
        typeof MediaSourceClass.isTypeSupported === "function";
    }

    _mseCodecs() {
      const MediaSourceClass = window.ManagedMediaSource || window.MediaSource;
      // Keep this list aligned with go2rtc's own VideoRTC MSE client. go2rtc
      // expects MP4 codec identifiers here, not generic tokens like "h264".
      const candidates = [
        "avc1.640029",
        "avc1.64002A",
        "avc1.640033",
        "hvc1.1.6.L153.B0",
        "mp4a.40.2",
        "mp4a.40.5",
        "flac",
        "opus",
      ];
      const supported = [];
      for (const codec of candidates) {
        try {
          if (MediaSourceClass.isTypeSupported(`video/mp4; codecs="${codec}"`)) {
            supported.push(codec);
          }
        } catch (_) {
          // Ignore codec probes that this WebView cannot parse.
        }
      }
      if (!supported.length) {
        return null;
      }
      return supported.join(",");
    }

    _mseCounters(mse) {
      const counters = {
        chunks: this._boundedCounter(mse.chunks),
        bytes: this._boundedCounter(mse.bytes),
        queue: this._boundedCounter(mse.queue.length),
        ready_state: this._boundedCounter(this._video?.readyState || 0),
      };
      const buffered = this._video?.buffered;
      counters.buffered_count = this._boundedCounter(buffered?.length || 0);
      let bufferedSeconds = 0;
      for (let index = 0; index < (buffered?.length || 0); index += 1) {
        bufferedSeconds += Math.max(0, buffered.end(index) - buffered.start(index));
      }
      counters.buffered_s = this._boundedCounter(bufferedSeconds);
      return counters;
    }

    _mseFallback(entityId, generation, reason) {
      if (
        generation !== this._requestGeneration ||
        !this.isConnected ||
        !this._video ||
        this._playbackMode !== "mse"
      ) {
        return;
      }
      this._reportDiagnostics("mse_fallback", {reason});
      this._destroyMSE();
      this._openWebRTC(entityId, generation);
    }

    _evictMSEBackBuffer(mse) {
      const video = this._video;
      if (!video || !mse.sourceBuffer || mse.sourceBuffer.updating) {
        return;
      }
      const buffered = video.buffered;
      if (!buffered?.length) {
        return;
      }
      const removeEnd = Number(video.currentTime || 0) - MSE_LIVE_BACK_BUFFER_SECONDS;
      if (removeEnd <= 0 || buffered.start(0) >= removeEnd) {
        return;
      }
      try {
        mse.sourceBuffer.remove(buffered.start(0), removeEnd);
      } catch (_) {
        // Buffer eviction is opportunistic; append flow remains authoritative.
      }
    }

    _pumpMSEQueue(mse) {
      if (
        this._mse !== mse ||
        !mse.sourceBuffer ||
        mse.sourceBuffer.updating ||
        !mse.queue.length
      ) {
        return;
      }
      try {
        this._evictMSEBackBuffer(mse);
        if (mse.sourceBuffer.updating) {
          return;
        }
        mse.sourceBuffer.appendBuffer(mse.queue.shift());
      } catch (_) {
        this._mseFallback(mse.entityId, mse.generation, "mse_append_error");
      }
    }

    _markFirstMSEFrame(mse) {
      if (
        this._mse !== mse ||
        mse.firstFrame ||
        mse.generation !== this._requestGeneration ||
        this._playbackMode !== "mse" ||
        !this.isConnected
      ) {
        return;
      }
      mse.firstFrame = true;
      for (const timer of mse.timers.splice(0)) {
        clearTimeout(timer);
      }
      const elapsed = this._viewStartTime
        ? (performance.now() - this._viewStartTime) / 1000
        : 0;
      this._setTransportLabel("MSE · первый кадр " + elapsed.toFixed(1) + " с");
      this._reportDiagnostics("mse_first_frame", {
        counters: this._mseCounters(mse),
      });
    }

    _openMSE(entityId, generation) {
      if (!this._mseSupported()) {
        this._reportDiagnostics("mse_fallback", {reason: "no_mediasource"});
        this._openWebRTC(entityId, generation);
        return;
      }
      const codecs = this._mseCodecs();
      if (!codecs) {
        this._reportDiagnostics("mse_fallback", {reason: "mse_unsupported_codec"});
        this._openWebRTC(entityId, generation);
        return;
      }

      const MediaSourceClass = window.ManagedMediaSource || window.MediaSource;
      const mediaSource = new MediaSourceClass();
      const objectUrl = URL.createObjectURL(mediaSource);
      const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
      const url =
        scheme +
        "//" +
        window.location.host +
        "/api/comelit/miniapp/camera/" +
        encodeURIComponent(entityId) +
        "/mse";
      let socket;
      try {
        socket = new WebSocket(url);
      } catch (_) {
        URL.revokeObjectURL(objectUrl);
        this._reportDiagnostics("mse_fallback", {reason: "mse_ws_error"});
        this._openWebRTC(entityId, generation);
        return;
      }

      this._playbackMode = "mse";
      this._setTransportLabel("MSE · подключение…");
      socket.binaryType = "arraybuffer";
      const mse = {
        entityId,
        generation,
        mediaSource,
        objectUrl,
        socket,
        sourceBuffer: null,
        queue: [],
        timers: [],
        chunks: 0,
        bytes: 0,
        firstChunk: false,
        firstFrame: false,
        ready: false,
        sourceOpen: false,
        negotiationTimer: null,
        firstChunkTimer: null,
        firstFrameTimer: null,
        onUpdateEnd: null,
        onError: null,
      };
      this._mse = mse;
      this._video.src = objectUrl;
      this._reportDiagnostics("mse_connect");

      const sendNegotiation = () => {
        if (
          this._mse === mse &&
          mse.sourceOpen &&
          socket.readyState === WebSocket.OPEN
        ) {
          socket.send(JSON.stringify({type: "mse", value: codecs}));
        }
      };

      const scheduleFallback = (delay, reason) => {
        const timer = setTimeout(() => {
          this._mseFallback(entityId, generation, reason);
        }, delay);
        mse.timers.push(timer);
        return timer;
      };
      // Only negotiation is timed from viewer start. Later deadlines are
      // stage-relative so a slow cold producer does not consume the chunk/frame
      // budgets before those stages are even reachable.
      mse.negotiationTimer = scheduleFallback(
        MSE_NEGOTIATION_TIMEOUT_MS,
        "mse_negotiation_failed",
      );

      mediaSource.addEventListener("sourceopen", () => {
        if (this._mse !== mse) {
          return;
        }
        mse.sourceOpen = true;
        sendNegotiation();
      }, {once: true});

      socket.onopen = () => {
        if (this._mse !== mse) {
          return;
        }
        this._setTransportLabel("MSE · согласование…");
        sendNegotiation();
      };

      socket.onmessage = (event) => {
        if (
          this._mse !== mse ||
          generation !== this._requestGeneration ||
          !this.isConnected
        ) {
          return;
        }
        if (typeof event.data === "string") {
          let message;
          try {
            message = JSON.parse(event.data);
          } catch (_) {
            this._mseFallback(entityId, generation, "mse_negotiation_failed");
            return;
          }
          if (message.type === "error") {
            this._mseFallback(entityId, generation, message.code || "mse_ws_error");
            return;
          }
          if (message.type !== "mse" || typeof message.value !== "string") {
            this._mseFallback(entityId, generation, "mse_negotiation_failed");
            return;
          }
          try {
            mse.sourceBuffer = mediaSource.addSourceBuffer(message.value);
          } catch (_) {
            this._mseFallback(entityId, generation, "mse_unsupported_codec");
            return;
          }
          mse.ready = true;
          if (mse.negotiationTimer) {
            clearTimeout(mse.negotiationTimer);
            mse.negotiationTimer = null;
          }
          mse.firstChunkTimer = scheduleFallback(
            MSE_FIRST_CHUNK_TIMEOUT_MS,
            "mse_first_chunk_timeout",
          );
          mse.onUpdateEnd = () => this._pumpMSEQueue(mse);
          mse.onError = () => this._mseFallback(entityId, generation, "mse_append_error");
          mse.sourceBuffer.addEventListener("updateend", mse.onUpdateEnd);
          mse.sourceBuffer.addEventListener("error", mse.onError);
          this._reportDiagnostics("mse_ready");
          this._setTransportLabel("MSE · ожидание кадра…");
          return;
        }

        if (!mse.sourceBuffer) {
          return;
        }
        const chunk = event.data instanceof ArrayBuffer
          ? event.data
          : event.data?.arrayBuffer
            ? null
            : null;
        if (!chunk) {
          return;
        }
        mse.chunks += 1;
        mse.bytes += chunk.byteLength || 0;
        mse.queue.push(chunk);
        if (!mse.firstChunk) {
          mse.firstChunk = true;
          if (mse.firstChunkTimer) {
            clearTimeout(mse.firstChunkTimer);
            mse.firstChunkTimer = null;
          }
          mse.firstFrameTimer = scheduleFallback(
            MSE_FIRST_FRAME_TIMEOUT_MS,
            "mse_first_frame_timeout",
          );
          this._reportDiagnostics("mse_first_chunk", {
            counters: this._mseCounters(mse),
          });
          this._video.play().catch((error) => {
            const state = this._playErrorState(error);
            this._reportDiagnostics("mse_error", {
              reason: "mse_append_error",
              state,
              counters: this._mseCounters(mse),
            });
          });
          const mark = () => this._markFirstMSEFrame(mse);
          if (typeof this._video.requestVideoFrameCallback === "function") {
            this._video.requestVideoFrameCallback(mark);
          } else {
            this._video.addEventListener("loadeddata", mark, {once: true});
          }
        }
        this._pumpMSEQueue(mse);
      };

      socket.onerror = () => {
        this._mseFallback(entityId, generation, "mse_ws_error");
      };
      socket.onclose = () => {
        if (this._mse === mse && !mse.firstFrame) {
          this._mseFallback(entityId, generation, "mse_ws_closed");
        }
      };
    }

    async _startHlsPlayback(source, generation) {
      const video = this._video;
      if (
        generation !== this._requestGeneration ||
        !this.isConnected ||
        !video
      ) {
        return;
      }

      this._playbackMode = "hls";
      this._setTransportLabel("HLS");
      const markHlsFrame = () => this._markFirstHlsFrame(generation);
      if (typeof video.requestVideoFrameCallback === "function") {
        video.requestVideoFrameCallback(markHlsFrame);
      } else {
        video.addEventListener("loadeddata", markHlsFrame, {once: true});
      }

      const HlsClass = window.Hls;
      if (
        HlsClass &&
        typeof HlsClass.isSupported === "function" &&
        HlsClass.isSupported()
      ) {
        const hls = new HlsClass({
          enableWorker: false,
          lowLatencyMode: true,
          backBufferLength: 30,
        });
        this._hls = hls;

        hls.on(HlsClass.Events.MANIFEST_PARSED, () => {
          if (
            generation !== this._requestGeneration ||
            !this.isConnected ||
            this._video !== video
          ) {
            return;
          }
          this._reportHlsMilestone("hls_manifest", generation, video);
          video.play().then(() => {
            this._reportDiagnostics("hls_play", {
              state: "resolved",
              counters: this._videoCounters(video),
            });
          }).catch((error) => {
            const state = this._playErrorState(error);
            this._reportDiagnostics("hls_play", {
              state,
              counters: this._videoCounters(video),
            });
            this._reportDiagnostics("hls_blocked", {
              state,
              counters: this._videoCounters(video),
            });
            this._setTransportLabel("HLS · нажмите Play");
          });
        });
        hls.on(HlsClass.Events.LEVEL_LOADED, () => {
          this._reportHlsMilestone("hls_level_loaded", generation, video);
        });
        hls.on(HlsClass.Events.FRAG_LOADED, () => {
          this._reportHlsMilestone("hls_frag_loaded", generation, video);
        });
        hls.on(HlsClass.Events.FRAG_BUFFERED, () => {
          this._reportHlsMilestone("hls_frag_buffered", generation, video);
        });
        hls.on(HlsClass.Events.BUFFER_APPENDED, () => {
          this._reportHlsMilestone("hls_buffer_appended", generation, video);
        });

        hls.on(HlsClass.Events.ERROR, (_event, data) => {
          this._reportDiagnostics("hls_error", {
            reason: this._hlsErrorReason(data),
            counters: {
              fatal: data?.fatal ? 1 : 0,
              ...this._videoCounters(video),
            },
          });
          if (
            !data?.fatal ||
            generation !== this._requestGeneration ||
            !this.isConnected
          ) {
            return;
          }
          const detail = data.details || data.type || "fatal";
          this._showPlaybackError(
            "Не удалось воспроизвести HLS-поток: " + detail,
          );
        });

        this._reportHlsMilestone("hls_manifest_request", generation, video);
        hls.loadSource(source);
        hls.attachMedia(video);
        return;
      }

      if (video.canPlayType("application/vnd.apple.mpegurl")) {
        this._reportHlsMilestone("hls_manifest_request", generation, video);
        video.src = source;
        try {
          this._reportHlsMilestone("hls_manifest", generation, video);
          await video.play();
          this._reportDiagnostics("hls_play", {
            state: "resolved",
            counters: this._videoCounters(video),
          });
        } catch (error) {
          const state = this._playErrorState(error);
          this._reportDiagnostics("hls_play", {
            state,
            counters: this._videoCounters(video),
          });
          this._reportDiagnostics("hls_blocked", {
            state,
            counters: this._videoCounters(video),
          });
          this._setTransportLabel("HLS · нажмите Play");
        }
        return;
      }

      this._showPlaybackError(
        "Этот браузер не поддерживает HLS или MediaSource.",
      );
    }

    async _openHls(entityId, generation) {
      try {
        const result = await fetchJson(
          "/api/comelit/miniapp/camera/" +
            encodeURIComponent(entityId) +
            "/stream",
          {
            method: "POST",
            headers: {"X-Comelit-MiniApp-Request": "1"},
          },
        );
        if (
          generation !== this._requestGeneration ||
          !this.isConnected ||
          !this._video
        ) {
          return;
        }

        await this._startHlsPlayback(result.url, generation);
      } catch (error) {
        if (generation !== this._requestGeneration || !this.isConnected) {
          return;
        }
        this._showPlaybackError(
          "Не удалось открыть видеопоток: " +
            (error?.message || "ошибка"),
        );
      }
    }

    _fallbackToHls(entityId, generation, reason = "stats_deadline_other") {
      // Historical invariant: every call still resolves through
      // _fallbackToHls(entityId, generation), with an added bounded reason.
      if (
        this._webrtcFallbackStarted ||
        generation !== this._requestGeneration ||
        !this.isConnected ||
        !this._video
      ) {
        return;
      }

      this._webrtcFallbackStarted = true;
      this._reportDiagnostics("fallback", {reason});
      // Invalidate any pending WebRTC video-frame callback before attaching
      // HLS to the same <video> element. Otherwise the first HLS frame can be
      // misreported as a successful WebRTC frame.
      this._playbackMode = "hls";
      this._destroyWebRTC();
      this._openHls(entityId, generation);
    }

    _openWebRTC(entityId, generation) {
      if (typeof RTCPeerConnection !== "function") {
        this._fallbackToHls(entityId, generation, "no_rtcpeerconnection");
        return;
      }

      const scheme = window.location.protocol === "https:" ? "wss:" : "ws:";
      const url =
        scheme +
        "//" +
        window.location.host +
        "/api/comelit/miniapp/camera/" +
        encodeURIComponent(entityId) +
        "/webrtc";

      let socket;
      try {
        socket = new WebSocket(url);
      } catch (_) {
        this._fallbackToHls(entityId, generation, "websocket_error");
        return;
      }
      this._websocket = socket;
      this._playbackMode = "webrtc";
      this._webrtcStartTime = performance.now();
      this._firstFrameSeen = false;
      this._setTransportLabel("WebRTC · подключение…");

      // This timeout covers signaling failure only. A remote track may be
      // announced before the first decodable frame arrives, so first-frame
      // waiting is diagnosed separately instead of being mistaken for success.
      this._webrtcTimer = setTimeout(() => {
        if (!this._remoteStream) {
          this._fallbackToHls(entityId, generation, "stats_deadline_other");
        }
      }, 6000);

      socket.onmessage = async (event) => {
        if (
          generation !== this._requestGeneration ||
          !this.isConnected ||
          this._websocket !== socket
        ) {
          return;
        }

        let message;
        try {
          message = JSON.parse(event.data);
        } catch (_) {
          return;
        }

        if (message.type === "config") {
          this._reportDiagnostics("config");
          try {
            const peer = new RTCPeerConnection(message.configuration || {});
            this._peerConnection = peer;
            this._remoteStream = new MediaStream();
            this._pendingRemoteCandidates = [];
            this._pendingLocalCandidates = [];
            this._webrtcSessionReady = false;
            this._webrtcTrackSeen = false;
            this._startWebRTCDiagnosticsSampler(peer, generation);

            // Mirror Home Assistant's native WebRTC player negotiation shape.
            // go2rtc may expose audio+video even though the Mini App stays muted.
            peer.addTransceiver("audio", {direction: "recvonly"});
            peer.addTransceiver("video", {direction: "recvonly"});

            peer.ontrack = (trackEvent) => {
              if (
                generation !== this._requestGeneration ||
                this._peerConnection !== peer ||
                !this._video
              ) {
                return;
              }

              if (trackEvent.track?.kind === "audio") {
                return;
              }

              this._webrtcTrackSeen = true;
              this._stopWebRTCDiagnosticsSampler();
              if (trackEvent.streams?.[0]) {
                this._remoteStream = trackEvent.streams[0];
              } else if (trackEvent.track) {
                this._remoteStream.addTrack(trackEvent.track);
              }
              this._video.srcObject = this._remoteStream;
              this._setTransportLabel("WebRTC · track получен, ждём кадр…");
              this._reportDiagnostics("track");
              if (this._webrtcTimer) {
                clearTimeout(this._webrtcTimer);
                this._webrtcTimer = null;
              }
              this._watchWebRTCFirstFrame(
                peer,
                this._video,
                entityId,
                generation,
              );
              this._video.play().catch(() => {
                // Telegram autoplay policy may require an explicit Play tap.
              });
            };

            peer.onicecandidate = (candidateEvent) => {
              if (!candidateEvent.candidate) {
                return;
              }
              const candidate = candidateEvent.candidate.toJSON();
              if (
                this._webrtcSessionReady &&
                socket.readyState === WebSocket.OPEN
              ) {
                socket.send(
                  JSON.stringify({
                    type: "candidate",
                    candidate,
                  }),
                );
              } else {
                this._pendingLocalCandidates.push(candidate);
              }
            };

            peer.oniceconnectionstatechange = () => {
              if (
                generation !== this._requestGeneration ||
                this._peerConnection !== peer
              ) {
                return;
              }
              const state = peer.iceConnectionState;
              if (!this._firstFrameSeen) {
                this._setTransportLabel("WebRTC · ICE " + state);
              }
              this._reportDiagnostics("ice", {state});
              if (state === "failed") {
                this._fallbackToHls(entityId, generation, "ice_failed");
              }
            };

            peer.onconnectionstatechange = () => {
              if (
                peer.connectionState === "failed" &&
                generation === this._requestGeneration
              ) {
                this._fallbackToHls(entityId, generation, "connection_failed");
              }
            };

            const offer = await peer.createOffer({
              offerToReceiveAudio: true,
              offerToReceiveVideo: true,
            });
            await peer.setLocalDescription(offer);
            this._reportDiagnostics("offer");

            // Match Home Assistant's native WebRTC player: include local ICE
            // candidates gathered before the provider session id arrives in
            // the initial SDP, then trickle only later candidates.
            let offerSdp = offer.sdp || "";
            while (this._pendingLocalCandidates.length) {
              const candidate = this._pendingLocalCandidates.pop();
              if (candidate?.candidate) {
                offerSdp += "a=" + candidate.candidate + "\r\n";
              }
            }

            if (socket.readyState === WebSocket.OPEN && offerSdp) {
              socket.send(
                JSON.stringify({
                  type: "offer",
                  sdp: offerSdp,
                }),
              );
            }
          } catch (_) {
            this._fallbackToHls(entityId, generation, "offer_error");
          }
          return;
        }

        const peer = this._peerConnection;
        if (!peer) {
          return;
        }

        if (message.type === "session") {
          this._webrtcSessionReady = true;
          if (socket.readyState === WebSocket.OPEN) {
            for (const candidate of this._pendingLocalCandidates.splice(0)) {
              socket.send(
                JSON.stringify({
                  type: "candidate",
                  candidate,
                }),
              );
            }
          }
          return;
        }

        if (message.type === "answer" && typeof message.answer === "string") {
          try {
            await peer.setRemoteDescription({
              type: "answer",
              sdp: message.answer,
            });
            this._reportDiagnostics("answer");
            for (const candidate of this._pendingRemoteCandidates.splice(0)) {
              await peer.addIceCandidate(candidate);
            }
          } catch (_) {
            this._fallbackToHls(entityId, generation, "answer_error");
          }
          return;
        }

        if (message.type === "candidate" && message.candidate) {
          try {
            const raw = message.candidate;
            const candidate =
              raw.sdpMid || raw.sdpMLineIndex != null
                ? new RTCIceCandidate(raw)
                : new RTCIceCandidate({
                    candidate: raw.candidate,
                    sdpMid: "0",
                  });
            if (peer.remoteDescription) {
              await peer.addIceCandidate(candidate);
            } else {
              this._pendingRemoteCandidates.push(candidate);
            }
          } catch (_) {
            this._fallbackToHls(entityId, generation, "candidate_error");
          }
          return;
        }

        if (message.type === "error") {
          this._fallbackToHls(
            entityId,
            generation,
            message.code === "miniapp_session_expired"
              ? "session_expired"
              : "answer_error",
          );
        }
      };

      socket.onerror = () => {
        this._fallbackToHls(entityId, generation, "websocket_error");
      };
      socket.onclose = () => {
        if (
          generation === this._requestGeneration &&
          !this._webrtcFallbackStarted
        ) {
          this._fallbackToHls(entityId, generation, "websocket_closed");
        }
      };
    }

    _render() {
      if (
        !this.isConnected ||
        !this._config?.entity ||
        this._video ||
        this._failed
      ) {
        return;
      }

      const entityId = this._config.entity;
      if (isIntercomCameraEntity(entityId)) {
        this._showPlaybackError("Видео подъезда доступно через WebCodecs.");
        return;
      }
      const state = this._hass?.states?.[entityId];
      const name = state?.attributes?.friendly_name || entityId;
      this._displayName = name;

      const shell = document.createElement("div");
      shell.className =
        "miniapp-video-shell " +
        (this._config.comelit_wall_surveillance ? "panel-surveillance" :
          this._config.show_name !== false ? "surveillance" : "intercom");

      const stage = document.createElement("div");
      stage.className = "miniapp-video-stage";

      const video = document.createElement("video");
      video.className = "miniapp-video";
      video.controls = !this._config.comelit_wall_surveillance;
      video.autoplay = true;
      video.muted = true;
      video.playsInline = true;
      video.setAttribute("playsinline", "");
      video.setAttribute("webkit-playsinline", "");
      video.addEventListener("playing", () => {
        if (this._panelStatus && video === this._video && video.videoWidth > 0 && video.readyState >= 2) {
          this._clearPanelStartupTimer();
          this._panelStatus.hidden = true;
        }
        this._reportDiagnostics("hls_state", {
          state: "playing",
          counters: this._videoCounters(video),
        });
      });
      video.addEventListener("pause", () => {
        this._reportDiagnostics("hls_state", {
          state: "paused",
          counters: this._videoCounters(video),
        });
      });
      video.addEventListener("ended", () => {
        this._reportDiagnostics("hls_state", {
          state: "ended",
          counters: this._videoCounters(video),
        });
      });
      video.addEventListener("seeking", () => {
        this._reportDiagnostics("hls_seek", {
          state: "seeking",
          counters: this._videoCounters(video),
        });
      });
      this._video = video;
      stage.appendChild(video);
      if (this._config.comelit_wall_surveillance) {
        this.setAttribute("data-panel-surveillance", "");
        const overlay = document.createElement("div");
        overlay.className = "panel-video-status";
        overlay.setAttribute("role", "status");
        const message = document.createElement("span");
        message.textContent = "Подключаем резервный поток…";
        const play = document.createElement("button");
        play.type = "button";
        play.textContent = "Воспроизвести";
        play.hidden = true;
        play.addEventListener("click", async () => {
          if (!this.isConnected || this._video !== video || this._panelPlay !== play) return;
          video.muted = true;
          try { await video.play(); }
          catch (_) {
            if (this._video === video && this._panelPlay === play) message.textContent = "Не удалось запустить видео. Повторите.";
          }
        });
        overlay.append(message, play);
        stage.appendChild(overlay);
        this._panelStatus = overlay;
        this._panelPlay = play;
      }
      shell.appendChild(stage);

      if (this._config.show_name !== false) {
        const label = document.createElement("div");
        label.className = "miniapp-video-label";
        label.textContent = name;
        this._labelElement = label;
        shell.appendChild(label);
      }

      this._replaceContent(shell);
      const generation = ++this._requestGeneration;
      this._viewStartTime = performance.now();
      this._firstHlsFrameSeen = false;
      this._webrtcFallbackStarted = false;
      this._startDiagnostics(entityId, generation);
      if (this._config.comelit_wall_surveillance) {
        // Preserve the existing MSE → WebRTC → HLS chain, but do not
        // leave a dead source as an unexplained black screen indefinitely.
        this._panelStartupTimer = setTimeout(() => {
          if (this.isConnected && this._requestGeneration === generation && this._video === video &&
              this._panelStatus && !this._panelStatus.hidden)
            this._showPlaybackError("Видеопоток не появился.");
        }, 40000);
      }

      this._openMSE(entityId, generation);
    }
  }

  if (!customElements.get("miniapp-picture-entity")) {
    customElements.define("miniapp-picture-entity", MiniAppPictureEntity);
  }

  window.loadCardHelpers = async () => ({
    createCardElement: async (config) => {
      if (config?.type !== "picture-entity" || !config?.entity) {
        throw new Error("Mini App supports only picture-entity viewers");
      }
      const viewer = document.createElement("miniapp-picture-entity");
      viewer.setConfig(config);
      return viewer;
    },
  });

  function setFatal(message) {
    card?.endEntranceViewing?.();
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
    fatalError.hidden = false;
    fatalError.textContent = message;
    startupStatus.textContent = "Ошибка";
  }

  const panelMode = document.documentElement.dataset.host === "panel";
  // The common Mini App presentation is independent of panel authentication
  // and its legacy capture/transport profile. Keep the explicit diagnostic UI.
  const compactMode = panelMode || !webcodecsDebug;
  let telegramLaunchEligible = !panelMode && compactMode;
  let telegramDeactivated = false;
  const telegramActive = () => !telegramDeactivated && telegram?.isActive !== false;
  const telegramNativeForeground = () => telegramActive() && !document.hidden &&
    telegram?.isActive === true;
  const telegramForeground = () => telegramActive() && !document.hidden &&
    (telegramNativeForeground() || document.hasFocus());
  // Observe genuine foreground before authentication too: a subsequent
  // background/resume during bootstrap is not an initial opening.
  let telegramForegroundSeen = telegramForeground();
  function retireTelegramPreview() {
    telegramLaunchEligible = false;
    if (hass) hass.comelitPreviewEpoch = null;
  }
  function observeTelegramCall(states) {
    const call = panelCall(states);
    if (call && ((call.state !== "idle" && !["unknown", "unavailable"].includes(call.state)) ||
        call.attributes?.event_id || call.attributes?.media_attached === true)) retireTelegramPreview();
  }
  function telegramPreviewEpoch() {
    // Native Android Telegram may be visibly active without DOM focus. An
    // older SDK without isActive retains the focus gate for automatic launch.
    if (!telegramLaunchEligible || !telegramForeground()) return null;
    telegramForegroundSeen = true;
    return 1;
  }
  if (panelMode) {
    const version = document.currentScript?.src.match(/\/frontend\/([0-9][0-9A-Za-z.\-]*)\/miniapp\/host\.js(?:$|[?#])/);
    if (version) console.info(`COMELIT_PANEL_FRONTEND=${version[1]}`);
  }
  const panelPair = document.getElementById("panelPair");
  const panelExit = document.getElementById("panelExit");
  const panelMute = document.getElementById("panelMute");
  const panelMuteStatus = document.getElementById("panelMuteStatus");
  let sessionRefresh = null;
  let panelStarted = false;
  let panelStarting = false;
  // Ordinary panel preview is authorized only by a fresh, explicit launcher
  // launch (or submitted pairing code). A retained WebView can be brought
  // forward by HA on Ring, indistinguishable from an Android focus event.
  const panelLaunchParams = new URLSearchParams(location.search);
  let panelPreviewSequence = 0;
  let panelPreviewEpoch = null;
  let panelLaunchConsumed = false;
  let panelPairGesture = false;

  function armPanelPreview() {
    if (panelLaunchConsumed || document.hidden || !document.hasFocus()) return;
    panelLaunchConsumed = true;
    if (panelPairGesture) {
      panelPairGesture = false;
      panelPreviewEpoch = ++panelPreviewSequence;
      return;
    }
    const visit = panelLaunchParams.get("visit");
    // The local HA script adds a fresh timestamp to the fixed trusted URL.
    // No password or authorization credential belongs in this URL. A
    // consumed visit cannot reopen video on refresh or after leaving the Mini App.
    const age = Date.now() - Number(visit);
    if (panelLaunchParams.get("manual") !== "1" || panelLaunchParams.get("auto") === "1" ||
        !/^\d{13}$/.test(visit || "") || age < -5000 || age > 20000) return;
    try {
      if (Number(sessionStorage.getItem("comelit-panel-last-visit")) >= Number(visit)) return;
      sessionStorage.setItem("comelit-panel-last-visit", visit);
    } catch (_) {
      // No durable single-use proof: do not open unattended video.
      return;
    }
    panelPreviewEpoch = ++panelPreviewSequence;
  }

  // Reads and action results from before a local exit belong to the old UI.
  let panelGeneration = 0;

  async function postSession(path, data) {
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), STATE_READ_TIMEOUT_MS);
    try {
      return await fetchJson("/api/comelit/miniapp/" + path, {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Comelit-MiniApp-Request": "1"},
        body: JSON.stringify(data),
        signal: request.signal,
      });
    } finally {
      clearTimeout(timeout);
    }
  }

  function requirePairing() {
    document.documentElement.classList.remove("wall-call-active");
    setFatal("Доступ панели завершён. Получите новый код сопряжения в настройках Comelit в Home Assistant.");
    ++panelGeneration;
    ++stateReadGeneration;
    panelStarting = false;
    sessionRefresh = null;
    refreshInFlight = 0;
    actionNonce = null;
    bootstrap = null;
    hass = null;
    // Disconnect all viewers, including the surveillance fallback.
    card.remove();
    card.hass = null;
    panelStarted = false;
    panelPreviewEpoch = null;
    panelPair.hidden = false;
    panelMute.hidden = true;
    panelMuteStatus.textContent = "";
    delete panelMute.dataset.event;
  }

  const hostAdapter = panelMode ? {
    authenticate: (data = {}) => postSession("panel/session", data),
    async refresh() {
      if (!sessionRefresh) {
        const generation = panelGeneration;
        sessionRefresh = (async () => {
          try {
            await this.authenticate();
          } catch (error) {
            if (error.status === 403 && generation === panelGeneration) requirePairing();
            throw error;
          }
          if (generation === panelGeneration) return refreshBootstrap(generation);
        })().finally(() => {
          if (generation === panelGeneration) sessionRefresh = null;
        });
      }
      return sessionRefresh;
    },
    isActive: () => !document.hidden,
    visibility(resume) {
      const restore = () => {
        if (!document.hidden && !panelStarted && panelPair.hidden) startPanel();
      };
      const foreground = () => {
        if (document.hidden) return;
        if (panelStarted) resume();
        else restore();
      };
      const hide = () => {
        panelPreviewEpoch = null;
        if (hass) hass.comelitPreviewEpoch = null;
      };
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) hide();
        else foreground();
      });
      // Reusing a retained page after returning to the launcher never arms an
      // idle preview. An explicit launcher action loads its NEW visit URL.
      window.addEventListener("focus", foreground);
      window.addEventListener("blur", hide);
      window.addEventListener("pagehide", hide);
      window.addEventListener("pageshow", (event) => {
        if (event.persisted) foreground();
      });
    },
    async close() {
      // A paired idle panel asks HA to return to its configured launcher.
      // The integration never chooses a device-specific application or URL.
      const generation = panelGeneration;
      try {
        const result = await postSession("panel/home", {});
        if (generation !== panelGeneration || !exitAttempted) return;
        if (result?.accepted === true) {
          startupStatus.textContent = "Запрос возврата отправлен. Если экран не сменился, используйте системную кнопку «Назад» или «Домой».";
          // If the queued HA action is rejected by a newer Ring (or the launcher
          // fails to leave the foreground), resume the visible viewer rather
          // than wait indefinitely for a focus event that may never fire.
          setTimeout(() => {
            if (generation === panelGeneration && exitAttempted && !document.hidden && !panelStarted) startPanel();
          }, STATE_READ_TIMEOUT_MS);
          return;
        }
      } catch (error) {
        // Do not let a delayed idle-exit request hide a new incoming Ring.
        if (generation !== panelGeneration || !exitAttempted) return;
        if (error?.status === 409) {
          if (!document.hidden) startPanel();
          return;
        }
      }
      // No device application is hardcoded in the browser. The local host
      // may still use its native Back/Home gesture when HA is unavailable.
      startupStatus.textContent = "Возврат не подтверждён. Используйте системную кнопку «Назад» или «Домой».";
      setTimeout(() => {
        if (generation === panelGeneration && exitAttempted && !document.hidden && !panelStarted) startPanel();
      }, STATE_READ_TIMEOUT_MS);
    },
  } : {
    async authenticate() {
      if (!telegram) throw new Error("Mini App должен быть открыт внутри Telegram.");
      telegram.ready();
      telegram.expand();
      if (!telegram.initData) throw new Error("Telegram не передал initData.");
      await postSession("session", {init_data: telegram.initData});
    },
    refresh() {
      setFatal("Сессия Mini App завершена. Закройте окно и откройте «Домофон» снова.");
    },
    isActive: telegramActive,
    visibility() {
      const invalidate = () => {
        if (telegramForegroundSeen) retireTelegramPreview();
        if (hass) hass.comelitPreviewEpoch = null;
      };
      const foreground = () => {
        if (!telegramForeground()) return;
        telegramForegroundSeen = true;
        if (!hass || !telegramLaunchEligible) return;
        // Do not supersede a fresh state read started by the card itself.
        // The next completed authoritative snapshot publishes this epoch.
        if (hass.comelitPreviewEpoch !== 1) refreshState().catch(() => {});
      };
      telegram?.onEvent?.("deactivated", () => {
        // Initial SDK activation can lag document startup. Only retire a
        // launch once an actual visible foreground has been observed.
        telegramDeactivated = true;
        invalidate();
        card._onEntrancePageHide?.();
      });
      telegram?.onEvent?.("activated", () => {
        telegramDeactivated = false;
        card._onEntrancePageShow?.();
        foreground();
      });
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) invalidate();
        else foreground();
      });
      window.addEventListener("pagehide", () => {
        telegramLaunchEligible = false;
        invalidate();
      });
      window.addEventListener("blur", () => {
        // Android may blur the HTML document while its native Mini App is
        // still active. Real visibility/SDK deactivation is handled above.
        if (!telegramNativeForeground()) invalidate();
      });
      window.addEventListener("focus", foreground);
    },
    close() { telegram.close(); },
  };

  function closePanel() {
    document.documentElement.classList.remove("wall-call-active");
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
    exitAttempted = true;
    panelPreviewEpoch = null;
    panelLaunchConsumed = true;
    if (hass) hass.comelitPreviewEpoch = null;
    ++panelGeneration;
    ++stateReadGeneration;
    panelStarted = false;
    panelStarting = false;
    sessionRefresh = null;
    refreshInFlight = 0;
    actionNonce = null;
    bootstrap = null;
    hass = null;
    card.remove();
    if (customElements.get("comelit-card")) card.hass = null;
    panelPair.hidden = true;
    panelMute.hidden = true;
    panelMuteStatus.textContent = "";
    startupStatus.classList.remove("ready");
    startupStatus.textContent = "Для возврата используйте системную кнопку «Назад» или «Домой».";
    hostAdapter.close();
  }

  function panelCall(states = hass?.states) {
    const id = bootstrap?.entity_registry.find((entry) =>
      entry.platform === "comelit" && entry.unique_id === "comelit_call_state")?.entity_id;
    return states?.[id];
  }

  async function readBootstrap() {
    const url = "/api/comelit/miniapp/bootstrap";
    if (!panelMode) return fetchJson(url);
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), STATE_READ_TIMEOUT_MS);
    try {
      return await fetchJson(url, {signal: request.signal});
    } finally {
      clearTimeout(timeout);
    }
  }

  async function refreshBootstrap(generation) {
    const result = await readBootstrap();
    if (generation === panelGeneration && !exitAttempted) {
      bootstrap = result;
      actionNonce = result.action_nonce;
    }
    return result;
  }

  function doorForEntity(entityId) {
    const entry = (bootstrap?.entity_registry || []).find(
      (candidate) =>
        candidate.entity_id === entityId &&
        candidate.platform === "comelit",
    );
    if (entry?.unique_id === "comelit_main_entrance_open_door") {
      return "entrance";
    }
    if (entry?.unique_id === "comelit_main_gate_open_door") {
      return "gate";
    }
    return null;
  }

  function buildHassAdapter() {
    if (!panelMode) observeTelegramCall(bootstrap.states);
    return {
      states: bootstrap.states || {},
      comelitMiniApp: true,
      comelitPanel: panelMode,
      comelitCompactUI: compactMode,
      comelitCompactLayout: active => document.documentElement.classList.toggle("wall-call-active", active),
      comelitCompactClose: panelMode ? closePanel : closeMiniApp,
      // A fresh authenticated Telegram opening authorizes at most one idle
      // preview. Re-activation, orientation changes and polls cannot rearm it.
      comelitPreviewEpoch: telegramPreviewEpoch(),
      comelitPanelMute: panelMode ? mutePanelRing : undefined,
      comelitPanelMuteState: panelMode ? () => ({
        disabled: panelMute.disabled || panelMute.hidden,
        accepted: panelMute.textContent === "Остановка запрошена",
        message: panelMuteStatus.textContent,
      }) : undefined,
      comelitHostActive: hostAdapter.isActive,
      // Only the authenticated Telegram host may substitute native
      // visibility for DOM focus. Older SDKs still allow an explicit tap
      // while visible, but cannot autoarm a preview without focus.
      ...(panelMode ? {} : {
        comelitHostForeground: () => telegramActive() && !document.hidden,
        comelitHostNativeForeground: telegramNativeForeground,
        comelitRetirePreview: retireTelegramPreview,
      }),
      comelitStateFresh: true,
      refreshComelitState: () => refreshState({fresh: true}),
      callWS: async (message) => {
        if (message?.type === "config/entity_registry/list") {
          return bootstrap.entity_registry || [];
        }
        if (message?.type === "config/label_registry/list") {
          return bootstrap.label_registry || [];
        }
        throw new Error("Unsupported Mini App callWS: " + String(message?.type));
      },
      callService: async (domain, service, data) => {
        if (domain !== "button" || service !== "press" || !data?.entity_id) {
          throw new Error("Unsupported Mini App service call");
        }

        const door = doorForEntity(data.entity_id);
        if (!door || !actionNonce) {
          throw new Error("Открытие сейчас недоступно.");
        }

        const usedNonce = actionNonce;
        const generation = panelGeneration;
        actionNonce = null;
        try {
          const result = await fetchJson(
            "/api/comelit/miniapp/door/" + encodeURIComponent(door),
            {
              method: "POST",
              headers: {
                "X-Comelit-MiniApp-Request": "1",
                "X-Comelit-Action-Nonce": usedNonce,
              },
            },
          );
          if (generation === panelGeneration) {
            actionNonce = result.action_nonce;
            await refreshState();
          }
          return result;
        } catch (error) {
          // Never retry the Door action. Only refresh state and obtain a new
          // nonce for a later, explicit user click.
          if (generation === panelGeneration) {
            try {
              const read = ++stateReadGeneration;
              await refreshBootstrap(generation);
              if (read === stateReadGeneration) applyState(bootstrap);
            } catch (_) {
              // Preserve the original action error.
            }
          }
          throw error;
        }
      },
    };
  }

  function applyState(result) {
    if (exitInFlight || exitAttempted) return;
    if (hass) {
      hass.states = result.states || {};
      hass.comelitStateFresh = true;
      if (panelMode) {
        // Publish the epoch only with a fresh authorized snapshot, never
        // before a retained WebView has refreshed on resume.
        armPanelPreview();
        hass.comelitPreviewEpoch = document.hidden || !document.hasFocus() ? null : panelPreviewEpoch;
        const call = panelCall();
        const eventId = call?.attributes?.event_id || "";
        panelMute.hidden = call?.state !== "ringing";
        if (panelMute.hidden || panelMute.dataset.event !== eventId) {
          panelMuteStatus.textContent = "";
        }
        if (panelMute.dataset.event !== eventId) {
          panelMute.dataset.event = eventId;
          panelMute.disabled = false;
          panelMute.textContent = "Выключить звонок";
        }
      }
      if (!panelMode) {
        observeTelegramCall(hass.states);
        hass.comelitPreviewEpoch = telegramPreviewEpoch();
      }
      card.hass = hass;
      startupStatus.classList.add("ready");
    }
  }

  async function refreshState({fresh = false} = {}) {
    if (!fresh && refreshInFlight) return;
    if (exitInFlight || exitAttempted) return;
    const generation = ++stateReadGeneration;
    refreshInFlight = generation;
    const request = new AbortController();
    const timeout = setTimeout(() => request.abort(), STATE_READ_TIMEOUT_MS);
    try {
      let result;
      try {
        result = await fetchJson("/api/comelit/miniapp/state", {signal: request.signal});
      } catch (error) {
        if (!panelMode || error.status !== 403 || generation !== stateReadGeneration ||
            exitAttempted) throw error;
        if (hass) {
          hass.comelitStateFresh = false;
          card.hass = hass;
        }
        result = await hostAdapter.refresh();
      }
      if (generation !== stateReadGeneration || exitInFlight || exitAttempted) return;
      applyState(result);
      return result.states;
    } catch (error) {
      if (generation !== stateReadGeneration || exitInFlight || exitAttempted) return;
      if (hass) {
        hass.comelitStateFresh = false;
        card.hass = hass;
      }
      throw error;
    } finally {
      clearTimeout(timeout);
      if (refreshInFlight === generation) refreshInFlight = 0;
    }
  }

  function scheduleRefresh() {
    if (refreshTimer) {
      clearInterval(refreshTimer);
    }
    refreshTimer = setInterval(() => {
      refreshState().catch((error) => {
        if (error?.status === 403) {
          if (!panelMode) hostAdapter.refresh();
          return;
        }
        startupStatus.classList.remove("ready");
        startupStatus.textContent =
          "Связь с Home Assistant: " + (error?.message || "ошибка");
      });
    }, 2000);
  }

  async function closeMiniApp(endCall = false) {
    if (exitInFlight || document.hidden || !hostAdapter.isActive()) return;
    // Stop ordinary surveillance immediately, including invalidating any
    // pending legacy helper. SDK close may throw or never deactivate.
    card?._stopPanelSurveillance?.();
    if (exitAttempted) {
      card?.endEntranceViewing?.();
      try { await hostAdapter.close(); }
      catch (_) { startupStatus.textContent = "Не удалось закрыть окно. Используйте кнопку закрытия приложения."; }
      return;
    }
    exitInFlight = true;
    document.documentElement.classList.add("miniapp-exiting");
    if (exitButton) exitButton.disabled = true;
    if (card) card.inert = true;
    if (refreshTimer) {
      clearInterval(refreshTimer);
      refreshTimer = null;
    }
    startupStatus.classList.remove("ready");
    startupStatus.textContent = "Завершение сеанса…";
    let released = false;
    try {
      const result = card?.requestMiniAppExit?.(endCall === true);
      if (result === null || await result === true) {
        released = true;
        card?.endEntranceViewing?.();
        if (!document.hidden && hostAdapter.isActive()) {
          await hostAdapter.close();
          return;
        }
      }
    } catch (_) {
      // Delivery or terminal proof is unknown. Never resend the command.
    } finally {
      exitAttempted = true;
      exitInFlight = false;
    }
    card?.endEntranceViewing?.();
    startupStatus.textContent = released
      ? "Сеанс завершён. Используйте кнопку закрытия приложения."
      : "Завершение вызова не подтверждено. Разговор может продолжаться.";
    startupStatus.scrollIntoView?.({block: "nearest"});
    if (exitButton) {
      exitButton.hidden = false;
      exitButton.dataset.exitRecovery = "true";
      exitButton.setAttribute("aria-label", "Закрыть окно");
      exitButton.title = "Закрыть окно";
      exitButton.append(" Закрыть окно");
      exitButton.disabled = false;
    }
  }

  exitButton?.addEventListener("click", closeMiniApp);

  async function start(data) {
    const generation = panelGeneration;
    await hostAdapter.authenticate(data);
    if (generation !== panelGeneration) return;
    const result = await readBootstrap();
    if (generation !== panelGeneration) return;
    // Dependent elements (for example the attached fallback viewer) resolve
    // the authorized bootstrap without waiting for the card custom element.
    // Publish it as soon as the read succeeds, then re-check generation after
    // awaiting the card definition before mutating the DOM.
    bootstrap = result;
    actionNonce = result.action_nonce;

    await customElements.whenDefined("comelit-card");
    if (generation !== panelGeneration) return;
    card.setConfig({
      default_tab: "intercom",
      webcodecs: {
        enabled: webcodecsDebug,
        surveillance_primary: true,
      },
      surveillance: {
        include: bootstrap.surveillance_entities || [],
      },
    });

    hass = buildHassAdapter();
    if (panelMode) {
      exitAttempted = false;
      panelStarted = true;
      panelPair.hidden = true;
      fatalError.hidden = true;
      if (!card.isConnected) startupStatus.after(card);
    }
    applyState(bootstrap);

    startupStatus.textContent = "Подключено";
    startupStatus.classList.add("ready");
    if (exitButton && typeof telegram?.close === "function") exitButton.hidden = false;
    scheduleRefresh();
  }

  async function startPanel(data) {
    if (panelStarting) return;
    panelStarting = true;
    if (data?.code && !document.hidden) {
      panelLaunchConsumed = false;
      panelPairGesture = true;
    }
    const generation = panelGeneration;
    try {
      await start(data);
    } catch (error) {
      if (generation !== panelGeneration) return;
      if (data) {
        setFatal(error.status === 403
          ? "Код не принят. Проверьте код или получите новый в Home Assistant."
          : "Не удалось выполнить сопряжение.");
      } else if (error.status === 403) {
        exitAttempted = false;
        requirePairing();
      } else {
        setFatal(error?.message || "Не удалось запустить Comelit Mini App");
      }
    } finally {
      if (generation === panelGeneration) panelStarting = false;
    }
  }

  async function mutePanelRing() {
    const call = panelCall();
    const eventId = call?.attributes?.event_id;
    if (!eventId || call.state !== "ringing" || panelMute.disabled || panelMute.hidden ||
        hass?.comelitStateFresh !== true || document.hidden || !panelStarted || exitAttempted) return;
    const generation = panelGeneration;
    panelMute.disabled = true;
    panelMuteStatus.textContent = "";
    card._updateWallControls?.();
    try {
      await postSession("panel/mute", {event_id: eventId});
      if (generation === panelGeneration && panelMute.dataset.event === eventId) {
        panelMute.textContent = "Остановка запрошена";
      }
    } catch (_) {
      if (generation !== panelGeneration || panelMute.dataset.event !== eventId || panelMute.hidden) return;
      panelMute.disabled = false;
      panelMuteStatus.textContent = "Остановка звонка не подтверждена.";
    } finally {
      if (generation === panelGeneration && panelMute.dataset.event === eventId) card._updateWallControls?.();
    }
  }

  if (panelMode) {
    panelExit.hidden = false;
    panelExit.addEventListener("click", closePanel);
    panelPair.addEventListener("submit", async (event) => {
      event.preventDefault();
      const code = panelPair.elements.code.value;
      panelPair.reset();
      const button = panelPair.querySelector("button");
      button.disabled = true;
      try {
        await startPanel({code});
      } finally {
        button.disabled = false;
      }
    });
    panelMute.addEventListener("click", mutePanelRing);
    hostAdapter.visibility(() => refreshState().catch(() => {}));
    startPanel();
  } else {
    hostAdapter.visibility();
    start().catch((error) => {
      if (!exitAttempted) setFatal(error?.message || "Не удалось запустить Comelit Mini App");
    });
  }
})();
