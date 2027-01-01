(() => {
  "use strict";

  const TAG = "miniapp-webcodecs-viewer";
  const PROTOCOL_VERSION = 2;
  const HEADER_BYTES = 36;
  const FLAG_KEY = 1;
  const FLAG_DELTA = 2;
  const FLAG_PTS_VALID = 4;
  const MAX_UNIT_BYTES = 1024 * 1024;
  const MAX_DECODER_SEED_BYTES = 256 * 1024;
  // Normal wire timestamps are unsigned (or 0 if unavailable).
  const DECODER_SEED_TIMESTAMP = -1;
  const CANARY_MS = 60_000;
  const MAX_DECODE_QUEUE = 8;
  const BACKLOG_STALL_MS = 2000;
  const EMBEDDED_STARTUP_TIMEOUT_MS = 15_000;
  const VIEWER_ACTIVITY_MS = 10_000;
  const AUDIO_V1 = 0xa1;
  const AUDIO_RATE = 8000;
  const AUDIO_SAMPLES = 160;
  const PANEL_AUDIO_CONTEXT_RATE = 16000;
  const PANEL_MIC_PERIOD_MS = 10;
  const PANEL_MIC_QUEUE_LIMIT = 8;
  const PANEL_MIC_MAX_AGE_MS = 180;
  const PANEL_RX_QUEUE_LIMIT = 8;
  const PANEL_RX_MAX_AGE_MS = 220;
  const PANEL_RX_MAX_DELAY_MS = 300;
  const PANEL_RX_LEAD_SECONDS = 0.20;
  const PANEL_RX_START_SECONDS = 0.10;

  function panelMicConstraints() {
    // On the tested PanelPRO WebView, the raw profile was audibly
    // cleaner than the AEC-enabled profile even with an AudioWorklet.
    return {echoCancellation: false, noiseSuppression: false, autoGainControl: false};
  }

  function safeEntityId(value) {
    const entityId = String(value || "");
    return /^camera\.[a-zA-Z0-9_]+$/.test(entityId) ? entityId : "";
  }

  function percentile(values, ratio) {
    if (!values.length) {
      return "n/a";
    }
    const sorted = [...values].sort((left, right) => left - right);
    const index = Math.min(sorted.length - 1, Math.floor((sorted.length - 1) * ratio));
    return sorted[index].toFixed(1);
  }

  function maxValue(values) {
    return values.length ? Math.max(...values).toFixed(1) : "n/a";
  }

  function fmt(value) {
    if (value === undefined || value === null || Number.isNaN(value)) {
      return "n/a";
    }
    if (typeof value === "number") {
      return value.toFixed(1);
    }
    return String(value);
  }

  function readUint64(view, offset) {
    return view.getUint32(offset, false) * 4294967296 +
      view.getUint32(offset + 4, false);
  }

  function parseFrame(buffer) {
    if (!(buffer instanceof ArrayBuffer) || buffer.byteLength < HEADER_BYTES) {
      throw new Error("malformed_frame");
    }
    const view = new DataView(buffer);
    const version = view.getUint8(0);
    const flags = view.getUint8(1);
    const reserved = view.getUint16(2, false);
    const sequence = view.getUint32(4, false);
    const pts = readUint64(view, 8);
    const sourceElapsedUs = readUint64(view, 16);
    const sendElapsedUs = readUint64(view, 24);
    const payloadLength = view.getUint32(32, false);
    if (version !== PROTOCOL_VERSION || reserved !== 0) {
      throw new Error("malformed_frame");
    }
    const key = Boolean(flags & FLAG_KEY);
    const delta = Boolean(flags & FLAG_DELTA);
    if (key === delta || flags & ~(FLAG_KEY | FLAG_DELTA | FLAG_PTS_VALID)) {
      throw new Error("malformed_frame");
    }
    if (payloadLength > MAX_UNIT_BYTES) {
      throw new Error("unit_too_large");
    }
    if (payloadLength !== buffer.byteLength - HEADER_BYTES) {
      throw new Error("malformed_frame");
    }
    return {
      sequence,
      type: key ? "key" : "delta",
      ptsValid: Boolean(flags & FLAG_PTS_VALID),
      pts,
      sourceElapsedUs,
      sendElapsedUs,
      payload: buffer.slice(HEADER_BYTES),
    };
  }

  class MiniAppWebCodecsViewer extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({mode: "open"});
      this._cameras = [];
      this._cameraFingerprint = "";
      this._hass = null;
      this._selected = "";
      this._rendered = false;
      this._embedded = false;
      this._autoStart = false;
      this._autoStartQueued = false;
      this._autoStartConsumed = false;
      this._terminalNotified = false;
      this._socket = null;
      this._decoder = null;
      this._videoGeneration = 0;
      this._running = false;
      this._runGeneration = 0;
      this._presentationBlocked = false;
      this._finalEmitted = false;
      this._timer = null;
      this._activityTimer = null;
      this._audioVisibility = () => {
        if (document.hidden) this._stopAudio();
      };
      this._audioPageHide = () => this._stopAudio();
      this._audioRequest = 0;
      this._micAwaitingReady = false;
      this._playbackRequest = 0;
      this._audioSources = new Set();
      this._backlogSince = null;
      this._pendingReceives = [];
      this._pendingDecodeStarts = [];
      this._pendingBinary = [];
      this._stats = this._newStats();
    }

    set cameras(value) {
      const next = Array.isArray(value)
        ? value.filter((camera) => {
            const entityId = safeEntityId(camera.entityId || camera.entity_id);
            const entrance = camera?.kind === "intercom_entrance";
            return entityId && (
              entrance ||
              !/comelit_(entrance|gate|intercom)/i.test(entityId)
            );
          })
        : [];
      const nextFingerprint = this._cameraListFingerprint(next);
      if (this._running) {
        this._refreshCounters();
        return;
      }
      if (nextFingerprint === this._cameraFingerprint && this._rendered) {
        this._syncControls();
        return;
      }
      this._cameras = next;
      this._cameraFingerprint = nextFingerprint;
      if (!this._selected || !this._cameras.some((camera) => this._cameraId(camera) === this._selected)) {
        this._selected = this._cameras.length ? this._cameraId(this._cameras[0]) : "";
      }
      this._render();
      this._maybeAutoStart();
    }

    set hass(value) {
      this._hass = value;
      if (!this._rendered) {
        this._render();
      } else {
        this._refreshCounters();
      }
      this._maybeAutoStart();
    }

    set embedded(value) {
      const next = value === true;
      if (next === this._embedded) {
        return;
      }
      this._embedded = next;
      this._autoStartConsumed = false;
      this._render();
      this._maybeAutoStart();
    }

    set autoStart(value) {
      this._autoStart = value === true;
      this._maybeAutoStart();
    }

    connectedCallback() {
      document.addEventListener("visibilitychange", this._audioVisibility);
      window.addEventListener("pagehide", this._audioPageHide);
      if (!this._rendered) {
        this._render();
      }
      this._maybeAutoStart();
    }

    disconnectedCallback() {
      document.removeEventListener("visibilitychange", this._audioVisibility);
      window.removeEventListener("pagehide", this._audioPageHide);
      this._stop("disconnect", false);
    }

    async parkEntrance() {
      const camera = this._cameras.find(
        (candidate) => this._cameraId(candidate) === this._selected,
      );
      if (
        !this._embedded ||
        camera?.kind !== "intercom_entrance" ||
        !this._running ||
        !this.isConnected
      ) {
        return false;
      }

      const query = this.eventId ? `?event_id=${encodeURIComponent(this.eventId)}` : "";
      try {
        if (!this._hass.comelitMiniApp) {
          return await this._hass.callApi(
            "POST", `comelit/entrance/${encodeURIComponent(this._selected)}/webcodecs${query}`
          );
        }
        const response = await fetch("/api/comelit/miniapp/entrance/park" + query, {
          method: "POST",
          headers: {"X-Comelit-MiniApp-Request": "1"},
          credentials: "same-origin",
          cache: "no-store",
        });
        return response.ok ? await response.json() : null;
      } catch (_) {
        return false;
      }
    }

    get liveSocket() {
      return this._socket?.readyState === WebSocket.OPEN ? this._socket : null;
    }

    requestAppExit(endCall = false) {
      if (this._appExitPromise) return this._appExitPromise;
      const socket = this.liveSocket;
      if (!this._embedded || !this._hass?.comelitMiniApp ||
          this._selectedCamera()?.kind !== "intercom_entrance") {
        return null;
      }
      // A current viewer without a working socket cannot confirm an exit.
      if (!socket) return Promise.resolve(false);
      // Send the scoped exit before local audio teardown. The server
      // revokes audio on app_exit itself. A separate off is not a hangup.
      this._presentationBlocked = true;
      if (this._timer) {
        clearTimeout(this._timer);
        this._timer = null;
      }
      this._appExitPromise = new Promise((resolve) => {
        let timer;
        const finish = (released) => {
          clearTimeout(timer);
          this._finishAppExit = null;
          resolve(released);
        };
        this._finishAppExit = finish;
        timer = setTimeout(() => finish(false), 20000);
        try {
          socket.send(JSON.stringify({type: endCall && this._callControl ? "hangup" : "app_exit"}));
        } catch (_) {
          finish(false);
        }
      });
      this._stopAudio("", false);
      this._clearCanvas();
      return this._appExitPromise;
    }

    get hangupPending() {
      return Boolean(this._running && (this._finishAppExit || (this._hangupAttempted && !this._hangupSettled)));
    }

    get _compactControls() {
      // Direct panel fixtures also exercise the compatibility profile. The
      // shared Mini App must never select that profile just to render controls.
      return this.compactControls === true || this.wallPanel === true;
    }

    get _independentVideo() {
      return this._compactControls && this._embedded && this._hass?.comelitMiniApp === true &&
        this._selectedCamera()?.kind === "intercom_entrance";
    }

    _videoFailure(reason, notifyServer = true) {
      const socket = this.liveSocket;
      if (!this._independentVideo || !this._videoIndependentAdmitted ||
          this._stats.intercomMediaReadyAt === null || !this._audioAvailable || !socket)
        return this._stop(["startup_timeout", "decode_backlog"].includes(reason) ? reason : this._attachedTerminalReason(reason), true);
      if (this._videoFailed) return;
      this._videoFailed = true;
      this._videoRetryPending = false;
      this._stats.error = reason;
      if (notifyServer) {
        try { socket.send(JSON.stringify({type:"video_pause"})); }
        catch (_) { this._stop("ws_error", true); return; }
      }
      ++this._videoGeneration;
      if (this._timer) clearTimeout(this._timer);
      this._timer = null;
      const decoder = this._decoder;
      this._decoder = null;
      if (decoder && decoder.state !== "closed") decoder.close();
      this._pendingBinary.length = this._pendingReceives.length = this._pendingDecodeStarts.length = 0;
      this._backlogSince = null;
      this._clearCanvas();
      const status = this.shadowRoot?.querySelector("[data-wall-video-status]");
      if (status) status.textContent = "Видео недоступно";
      this._syncControls();
    }

    _armVideoTimeout(socket, delay = EMBEDDED_STARTUP_TIMEOUT_MS) {
      if (this._timer) clearTimeout(this._timer);
      this._timer = setTimeout(() => {
        this._timer = null;
        if (socket !== this._socket || !this._running) return;
        const elapsed = performance.now() - this._videoLastDecodedAt;
        if (Number.isFinite(this._videoLastDecodedAt) && elapsed < EMBEDDED_STARTUP_TIMEOUT_MS) {
          this._armVideoTimeout(socket, Math.max(1, EMBEDDED_STARTUP_TIMEOUT_MS - elapsed));
          return;
        }
        this._videoFailure("startup_timeout");
      }, delay);
    }

    async retryVideo() {
      const socket = this.liveSocket;
      if (!this._videoFailed || !this._audioCurrent(socket) || !this._independentVideo) return;
      this._videoFailed = false;
      this._videoLastDecodedAt = null;
      this._videoWaitingKey = true;
      this._videoRetryPending = true;
      const generation = ++this._videoRetryGeneration;
      this._clearCanvas();
      const status = this.shadowRoot?.querySelector("[data-wall-video-status]");
      if (status) status.textContent = "Ожидаем видео…";
      this._armVideoTimeout(socket);
      this._syncControls();
      try { socket.send(JSON.stringify({type:"video_retry", generation})); }
      catch (_) { this._stop("ws_error", true); }
      // No decoder or buffered frame is admitted until the server confirms
      // this generation immediately before its first resumed random access AU.
    }

    _compactAudioAllowed() {
      // A manual preview has its own existing native binding and no Ring ID.
      // Never interpret idle as permission on a viewer attached to a call.
      return this._compactControls && (this.eventId ? this._callPhase === "in_call" :
        this._callPhase === null || this._callPhase === "idle");
    }

    get wallRejoinSafe() {
      return Boolean(this._compactControls && this.eventId &&
        (this._callPhase === null || this._callPhase === undefined || this._callPhase === "ringing" ||
          (["answering", "in_call"].includes(this._callPhase) && this._callControl === false)) &&
        !this._answerAttempted && !this._hangupAttempted && !this._appExitPromise);
    }

    wallControlState() {
      if (!this._compactControls) return {};
      const current = this._audioCurrent(this.liveSocket);
      const active = this._compactAudioAllowed();
      const stage = this._panelAnswerAudio;
      const rxRequested = Boolean(this._audioListening || (stage && !stage.rxDone));
      const listening = Boolean(this._audioListenSocket && this._audioListenSocket === this.liveSocket &&
        (this._wallRxConfirmed || this._audioRxMessage === "Звук включён"));
      const stagedMic = Boolean(stage && !stage.txDone);
      const micOn = Boolean(this._audioStream && ["ready", "active"].includes(this._micState));
      return {phase: this._callPhase, answer: Boolean(this.eventId) && current && this._audioAvailable && this._callPhase === "ringing" && !this._answerAttempted,
        hangup: Boolean(this.eventId) && current && this._hangupAvailable,
        endCall: Boolean(this.eventId) && current && this._callControl, listen: current && active && this._audioAvailable,
        mic: current && active && ((this._audioTx && this._micBinding !== null) || this._micState === "pending" || stagedMic),
        listening, rxRequested, rxPending: rxRequested && !listening, micOn, micPending: this._micState === "pending" || stagedMic,
        videoRetry: current && this._independentVideo && this._videoFailed,
        message: [this._answerMessage, this._hangupMessage,
          this._audioRxMessage && !["Звук включён", "Ожидаем аудио…"].includes(this._audioRxMessage) ? this._audioRxMessage : "",
          this._micMessage && !["Микрофон готов", "Микрофон включён", "Микрофон выключен"].includes(this._micMessage) ? this._micMessage : ""
        ].filter(Boolean).join(" · ")};
    }

    wallAction(action) {
      const state = this.wallControlState();
      if (!state[action]) return;
      if (action === "answer") this._requestAnswer();
      else if (action === "hangup") this._requestHangup();
      else if (action === "listen") {
        const stage = this._panelAnswerAudio;
        if (stage && !stage.rxDone) {
          stage.rxDone = true;
          this._audioRxMessage = "";
          this._commitPanelAnswerAudio();
          this._syncControls();
        } else this._listenAudio();
      } else if (action === "mic") {
        if (this._panelAnswerAudio && !this._panelAnswerAudio.txDone) {
          this._cancelPanelAnswerMic(this._panelAnswerAudio, "Микрофон выключен");
          this._commitPanelAnswerAudio();
          this._syncControls();
        } else if (this._micState === "pending") this._stopMic("Микрофон выключен");
        else this._toggleMic();
      }
    }

    // A deliberate Mini App Answer authorizes duplex audio; no request is
    // made by Ring, video preview, remote Answer, or a reconnect. Prepare
    // browser permissions in the gesture, but do not claim or transmit until
    // the same socket's affirmative Answer, in_call phase and fresh binding.
    _preparePanelAnswerAudio(socket) {
      this._cancelPanelAnswerAudio();
      const stage = {socket, eventId: this.eventId, accepted: false, contextReady: false,
        rxDone: false, txDone: false, stream: null, timer: null};
      this._panelAnswerAudio = stage;
      stage.timer = setTimeout(() => {
        if (this._panelAnswerAudio === stage) {
          if (!stage.rxDone) this._audioRxMessage = "Звук не подтверждён.";
          if (!stage.txDone) this._micMessage = "Микрофон не подтверждён.";
          this._cancelPanelAnswerAudio();
          this._syncControls();
        }
      }, 15000);
      try {
        const context = this._audioContextForGesture();
        stage.context = context;
        context.resume().then(() => {
          if (this._panelAnswerAudio !== stage) return;
          if (context.state !== "running") throw new Error("audio_unavailable");
          stage.contextReady = true;
          this._commitPanelAnswerAudio();
        }).catch(() => {
          if (this._panelAnswerAudio !== stage) return;
          this._audioRxMessage = "Не удалось включить звук.";
          this._micMessage = "Микрофон недоступен.";
          this._cancelPanelAnswerAudio();
          this._syncControls();
        });
        // The permission promise is scoped to this exact Answer. Returned
        // tracks remain disabled, with no processor or transport claim.
        const devices = navigator.mediaDevices;
        if (!devices?.getUserMedia) throw new Error("microphone_unavailable");
        devices.getUserMedia({audio: this.wallPanel ? panelMicConstraints() : {echoCancellation: true}}).then(stream => {
          if (this._panelAnswerAudio !== stage || stage.txDone || !this._audioCurrent(socket)) {
            for (const track of stream.getTracks()) track.stop();
            return;
          }
          for (const track of stream.getAudioTracks()) track.enabled = false;
          stage.stream = stream;
          this._commitPanelAnswerAudio();
        }).catch(() => {
          if (this._panelAnswerAudio !== stage || stage.txDone) return;
          this._cancelPanelAnswerMic(stage, "Микрофон недоступен.");
          this._commitPanelAnswerAudio();
          this._syncControls();
        });
      } catch (_) {
        if (stage.context) {
          // A microphone API/permission failure does not revoke playback.
          this._cancelPanelAnswerMic(stage, "Микрофон недоступен.");
          this._commitPanelAnswerAudio();
        } else {
          this._audioRxMessage = "Звук недоступен.";
          this._micMessage = "Микрофон недоступен.";
          this._cancelPanelAnswerAudio();
        }
      }
    }

    _cancelPanelAnswerMic(stage, message = "") {
      if (!stage || stage.txDone) return;
      stage.txDone = true;
      for (const track of stage.stream?.getTracks() || []) track.stop();
      stage.stream = null;
      if (!this._audioStream && this._micState !== "pending") this._micState = "off";
      if (message) this._micMessage = message;
    }

    _cancelPanelAnswerAudio() {
      const stage = this._panelAnswerAudio;
      if (!stage) return;
      this._panelAnswerAudio = null;
      clearTimeout(stage.timer);
      this._cancelPanelAnswerMic(stage);
      if (!this._audioListening && !this._audioStream && this._micState !== "pending" && this._audioContext === stage.context) this._closeAudioContext();
    }

    _commitPanelAnswerAudio() {
      const stage = this._panelAnswerAudio;
      if (!stage) return;
      if (stage.rxDone && stage.txDone) {
        this._cancelPanelAnswerAudio();
        this._syncControls();
        return;
      }
      if (!stage.accepted || this._callPhase !== "in_call" || !stage.contextReady) return;
      const socket = stage.socket;
      if (stage.eventId !== this.eventId || !this._audioCurrent(socket) || stage.context !== this._audioContext) {
        this._cancelPanelAnswerAudio();
        return;
      }
      if (!stage.rxDone) {
        stage.rxDone = true;
        this._wallRxConfirmed = false;
        if (this._audioAvailable && this._audioCommand("listen", socket)) {
          this._audioListening = true;
          this._audioListenSocket = socket;
          this._audioRxMessage = "Ожидаем аудио…";
        } else this._audioRxMessage = "Звук недоступен.";
      }
      if (!stage.txDone && stage.stream && this._audioTx && this._micBinding !== null) {
        const stream = stage.stream;
        stage.stream = null;
        stage.txDone = true;
        // Transfer ownership synchronously before cancel/finalize. _toggleMic
        // revalidates the binding through its asynchronous Worklet setup.
        this._toggleMic({stream, context: stage.context, socket, binding: this._micBinding});
      }
      if (stage.rxDone && stage.txDone) this._cancelPanelAnswerAudio();
      this._syncControls();
    }

    _requestAnswer() {
      const socket = this.liveSocket;
      if (!socket || this._callPhase !== "ringing" || this._answerAttempted ||
          this._hangupAttempted || this._presentationBlocked || document.hidden) return;
      this._answerAttempted = true;
      this._answerMessage = "Запрос ответа…";
      if (this._compactControls) this._preparePanelAnswerAudio(socket);
      try {
        socket.send(JSON.stringify({type: "answer"}));
      } catch (_) {
        this._answerMessage = "Ответ на вызов не подтверждён.";
        this._cancelPanelAnswerAudio();
      }
      this._syncControls();
    }

    _setCallPhase(phase) {
      this._callPhase = phase;
      if (phase === "answering") this._answerMessage = "Подключение разговора…";
      if (phase === "in_call" || phase === "ending") this._answerMessage = "";
      if (phase === "error") this._answerMessage = "Ответ на вызов не подтверждён.";
      if (this._compactControls && (this.eventId ? ["ending", "idle", "error"].includes(phase) : phase !== "idle")) this._stopAudio();
    }

    _requestHangup() {
      const socket = this.liveSocket;
      if (!socket || !this._hangupAvailable || this._hangupAttempted ||
          this._presentationBlocked || document.hidden) return;
      this._stopAudio();
      this._hangupAttempted = true;
      this._hangupMessage = "Завершение вызова…";
      try {
        socket.send(JSON.stringify({type: "hangup"}));
      } catch (_) {
        this._hangupSettled = true;
        this._hangupMessage = "Завершение вызова не подтверждено.";
      }
      this._syncControls();
    }

    _sendViewerActivity(socket) {
      if (!socket || socket !== this._socket || !this._running || !this.isConnected ||
          socket.readyState !== WebSocket.OPEN || socket.bufferedAmount > 0 ||
          this._presentationBlocked || this._appExitPromise ||
          document.hidden || this._hass?.comelitHostActive?.() === false) {
        return;
      }
      try {
        socket.send(JSON.stringify({type: "viewer_active"}));
      } catch (_) {
        // No retries or new connection: the server's existing lease expires.
      }
    }

    _startViewerActivity(socket) {
      if (this._activityTimer !== null || !this._hass?.comelitMiniApp ||
          this._selectedCamera()?.kind !== "intercom_entrance" ||
          socket !== this._socket || !this._running) {
        return;
      }
      this._sendViewerActivity(socket);
      this._activityTimer = setInterval(
        () => this._sendViewerActivity(socket), VIEWER_ACTIVITY_MS
      );
    }

    blockPresentation(blocked) {
      this._presentationBlocked = blocked;
      this._syncControls();
      if (blocked) {
        this._stopAudio();
        this._clearCanvas();
      } else if (this._activityTimer !== null) {
        // The card has revalidated the same viewing intent after resume.
        this._sendViewerActivity(this._socket);
      }
    }

    _audioCurrent(socket) {
      return Boolean(socket && socket === this.liveSocket && this._running &&
        this.isConnected && !this._presentationBlocked && !this._hangupAttempted && !document.hidden &&
        this._hass?.comelitHostActive?.() !== false && (!this._compactControls || this._hass?.comelitStateFresh === true));
    }

    _audioCommand(action, socket = this.liveSocket) {
      if (!socket) return false;
      try {
        const binding = action === "claim" ? {binding: this._micBinding} : {};
        socket.send(JSON.stringify({type: "audio", v: 1, action, ...binding}));
        return true;
      } catch (_) {
        return false;
      }
    }

    _audioContextForGesture() {
      const Context = globalThis.AudioContext || globalThis.webkitAudioContext;
      if (!Context) throw new Error("audio_unavailable");
      if (!this._audioContext) {
        let context;
        if (this.wallPanel) {
          // PanelPRO exposes a 16 kHz microphone track. Avoid the unnecessary
          // track-to-44.1 kHz conversion in legacy Android WebView; the wire
          // format stays at 8 kHz and both directions share this context.
          let fallback = false;
          try { context = new Context({sampleRate: PANEL_AUDIO_CONTEXT_RATE}); }
          catch (_) { fallback = true; context = new Context(); }
          this._stats.panelAudioContext = [PANEL_AUDIO_CONTEXT_RATE,
            Number.isFinite(context.sampleRate) ? context.sampleRate : 0, Number(fallback)].join(",");
        } else context = new Context();
        this._audioContext = context;
        context.onstatechange = () => {
          if (context === this._audioContext &&
              ["suspended", "interrupted", "closed"].includes(context.state)) {
            this._stopAudio("Звук приостановлен.");
          }
        };
      }
      return this._audioContext;
    }

    async _listenAudio() {
      const socket = this.liveSocket;
      if (!this._audioAvailable || !this._audioCurrent(socket) || (this._compactControls && !this._compactAudioAllowed())) return;
      if (this._audioListening) {
        this._stopPlayback();
        return;
      }
      const request = ++this._playbackRequest;
      this._audioListening = true;
      this._wallRxConfirmed = false;
      this._audioRxMessage = "Ожидаем аудио…";
      this._syncControls();
      try {
        const context = this._audioContextForGesture();
        await context.resume();
        if (request !== this._playbackRequest) return;
        if (context !== this._audioContext || !this._audioCurrent(socket)) {
          this._stopPlayback();
          return;
        }
        if (context.state !== "running") throw new Error("audio_unavailable");
        if (this._audioListenSocket !== socket) {
          if (!this._audioCommand("listen", socket)) throw new Error("audio_transport");
          this._audioListenSocket = socket;
        }
      } catch (_) {
        if (request === this._playbackRequest) this._stopPlayback("Не удалось включить звук.");
      }
    }

    async _toggleMic(prepared = null) {
      const socket = this.liveSocket;
      if (!this._audioCurrent(socket) || !this._audioTx || this._micBinding === null ||
          (this._compactControls && !this._compactAudioAllowed()) ||
          (prepared && (prepared.socket !== socket || prepared.binding !== this._micBinding ||
            prepared.context !== this._audioContext || this._audioStream || this._micState === "pending"))) {
        for (const track of prepared?.stream?.getTracks() || []) track.stop();
        return;
      }
      if (this._audioStream) {
        const mute = this._micState !== "muted";
        this._micState = mute ? "muted" : "pending";
        this._micAwaitingReady = !mute;
        this._resetMicFrame?.();
        for (const track of this._audioStream.getAudioTracks()) track.enabled = !mute && !this._compactControls;
        if (!this._audioCommand(mute ? "mute" : "unmute", socket)) {
          this._stopMic("Связь с микрофоном потеряна.");
        }
        this._syncControls();
        return;
      }
      if (this._micState === "pending") return;
      const request = ++this._audioRequest;
      this._micAwaitingReady = false;
      this._micState = "pending";
      this._micMessage = "Запрашиваем доступ к микрофону…";
      this._syncControls();
      let stream = prepared?.stream, worklet;
      const initialBinding = this._micBinding;
      try {
        const devices = navigator.mediaDevices;
        if (!prepared && !devices?.getUserMedia) throw new Error("microphone_unavailable");
        const context = prepared?.context || this._audioContextForGesture();
        const resumed = prepared ? Promise.resolve(context.state === "running") : context.resume().then(() => true, () => false);
        // Use the same raw capture profile for the staged Answer and
        // manual PanelPRO microphone. Ordinary viewers retain AEC.
        const audio = this.wallPanel ? panelMicConstraints() : {echoCancellation: true};
        if (!prepared) stream = await devices.getUserMedia({audio});
        if (request !== this._audioRequest || !this._audioCurrent(socket) ||
            context !== this._audioContext) {
          for (const track of stream.getTracks()) track.stop();
          return;
        }
        if (this._compactControls) for (const track of stream.getAudioTracks()) track.enabled = false;
        this._audioStream = stream;
        if (!await resumed || context.state !== "running") throw new Error("audio_unavailable");
        if (request !== this._audioRequest || !this._audioCurrent(socket)) {
          for (const track of stream.getTracks()) track.stop();
          if (stream === this._audioStream) this._stopMic();
          return;
        }
        if (!stream.getAudioTracks().some((track) => track.readyState === "live" && !track.muted)) {
          throw new Error("microphone_unavailable");
        }
        for (const track of stream.getAudioTracks()) {
          const lost = () => {
            if (stream === this._audioStream) this._stopMic("Доступ к микрофону потерян.");
          };
          track.addEventListener("ended", lost, {once: true});
          track.addEventListener("mute", lost, {once: true});
        }
        const binding = prepared ? initialBinding : this._micBinding;
        worklet = this.wallPanel ? await this._preparePanelMicWorklet(context) : null;
        if (request !== this._audioRequest || stream !== this._audioStream ||
            context !== this._audioContext || context.state !== "running" || !this._audioCurrent(socket) ||
            !this._audioTx || binding !== this._micBinding ||
            (this._compactControls && !this._compactAudioAllowed())) {
          worklet?.port.close();
          if (stream === this._audioStream) this._stopMic();
          else for (const track of stream.getTracks()) track.stop();
          return;
        }
        // An Answer-staged track remains disabled through native claim.
        // Only a matching ready acknowledgement enables capture.
        this._startMicCapture(context, stream, socket, worklet);
        this._micMessage = "Проверяем доступ к разговору…";
        this._micAwaitingReady = true;
        if (!this._audioCommand("claim", socket)) throw new Error("audio_transport");
        this._syncControls();
      } catch (_) {
        if (worklet && this._micProcessor !== worklet) worklet.port.close();
        for (const track of stream?.getTracks() || []) track.stop();
        if (request === this._audioRequest) this._stopMic("Микрофон недоступен.");
      }
    }

    async _preparePanelMicWorklet(context) {
      const fallback = reason => {
        // Do not log URLs, exception details, credentials or samples.
        console.warn("P139_PANEL_MIC_WORKLET_FALLBACK=" + reason);
        return null;
      };
      if (!context.audioWorklet?.addModule || !globalThis.AudioWorkletNode) return fallback("unsupported");
      // The panel index serves a versioned same-origin module. Keep version
      // parity with the loaded script rather than mixing incompatible assets.
      const script = document.querySelector?.('script[src$="/miniapp/webcodecs.js"],script[src="miniapp/webcodecs.js"]');
      if (!script?.src) return fallback("script_missing");
      let timer;
      try {
        const url = new URL("panel-mic-worklet.js", script.src);
        if (url.origin !== location.origin) return fallback("origin_mismatch");
        await Promise.race([
          context.audioWorklet.addModule(url.href),
          new Promise((_, reject) => { timer = setTimeout(() => reject(new Error("worklet_timeout")), 3000); }),
        ]);
        return new AudioWorkletNode(context, "comelit-panel-mic", {
          numberOfInputs: 1, numberOfOutputs: 1, outputChannelCount: [1],
          channelCount: 1, channelCountMode: "explicit",
        });
      } catch (_) {
        return fallback("module_or_node_failed");
      } finally {
        if (timer !== undefined) clearTimeout(timer);
      }
    }

    _startMicCapture(context, stream, socket, worklet = null) {
      const source = context.createMediaStreamSource(stream);
      // A small native Web Audio buffer keeps capture on the existing viewer.
      // Only the input buffer is read. The output buffer stays silent.
      const processor = worklet || context.createScriptProcessor(512, 1, 1);
      const packet = new Uint8Array(1 + 2 * AUDIO_SAMPLES);
      packet[0] = AUDIO_V1;
      const pcm = new DataView(packet.buffer);
      const ratio = context.sampleRate / AUDIO_RATE;
      const panel = this.wallPanel;
      if (panel) {
        this._stats.panelMicCaptureMode = worklet ? "worklet" : "script";
        // Scalar-only effective settings. Never log device identifiers or PCM.
        try {
          const settings = stream.getAudioTracks()[0]?.getSettings?.() || {};
          const bit = key => typeof settings[key] === "boolean" ? Number(settings[key]) : -1;
          this._stats.panelMicSettings = [bit("echoCancellation"), bit("noiseSuppression"), bit("autoGainControl"),
            Number.isFinite(settings.sampleRate) ? settings.sampleRate : 0,
            Number.isFinite(settings.channelCount) ? settings.channelCount : 0].join(",");
        } catch (_) { this._stats.panelMicSettings = "-1,-1,-1,0,0"; }
      }
      const binding = this._micBinding;
      const queue = [];
      let timer = null, nextSendAt = 0;
      let used = 0, sum = 0, count = 0, lastCallback = 0;
      let previousPlaybackTime = null, previousBlockSeconds = 0;
      let previousRaw = null, previousPcm = null;
      let pcmBoundary = false;
      const clearQueue = () => {
        if (timer !== null) clearTimeout(timer);
        timer = null;
        if (panel) this._stats.panelMicCleared += queue.length;
        queue.length = 0;
        nextSendAt = 0;
      };
      const resetCapture = (gap = false) => {
        if (panel) {
          this._stats.panelMicPartialDiscarded += count;
          if (gap) this._stats.panelMicCaptureResets += 1;
        }
        used = 0; sum = 0; count = 0; lastCallback = 0;
        previousPlaybackTime = null; previousBlockSeconds = 0;
        previousRaw = previousPcm = null;
        pcmBoundary = false;
      };
      let workletGeneration = 0;
      let workletEnabled = false;
      const setWorkletEnabled = enabled => {
        if (!worklet || workletEnabled === enabled) return;
        workletEnabled = enabled;
        worklet.port.postMessage({type: "state", generation: ++workletGeneration, enabled});
      };
      this._panelMicWorkletSetEnabled = worklet ? setWorkletEnabled : null;
      const reset = () => {
        setWorkletEnabled(false);
        resetCapture();
        clearQueue();
      };
      this._resetMicFrame = reset;
      this._micSource = source;
      this._micProcessor = processor;
      const send = (frame, frames = 1) => {
        try {
          socket.send(frame);
          this._stats.audioMicWsFrames += frames;
        } catch (_) {
          this._stopMic("Связь с микрофоном потеряна.");
          return false;
        }
        if (this._micState === "ready") {
          this._micState = "active";
          this._micMessage = "Микрофон включён";
          this._syncControls();
        }
        return true;
      };
      // The old Android WebView can deliver microphone callbacks in bursts.
      // WebSocket.bufferedAmount rises synchronously on send; a callback must
      // not discard every subsequent completed 20 ms frame. Bound the local
      // queue and pace the unsent frames instead. Native still owns RTP pacing.
      const panelCurrent = () => this._audioStream === stream &&
        this._micProcessor === processor && this._audioContext === context &&
        context.state === "running" && this._compactAudioAllowed() &&
        this._audioTx && this._micBinding === binding && binding !== null &&
        this._audioCurrent(socket) && ["ready", "active"].includes(this._micState);
      const schedule = () => {
        if (timer === null && queue.length) {
          timer = setTimeout(drain, Math.max(0, nextSendAt - performance.now()));
        }
      };
      const drain = () => {
        timer = null;
        if (!panelCurrent()) { reset(); return; }
        const now = performance.now();
        if (now < nextSendAt) { schedule(); return; }
        for (let i = queue.length - 1; i >= 0; i--) {
          if (queue[i].expires <= now) {
            queue.splice(i, 1);
            this._stats.panelMicDropped += 1;
          }
        }
        if (!queue.length) return;
        // A single bounded message transports the fresh contiguous frames.
        // HA owns 20ms pacing; no burst is passed to the native FIFO.
        nextSendAt = now + PANEL_MIC_PERIOD_MS;
        if (socket.bufferedAmount === 0) {
          const count = queue.length;
          const batch = new Uint8Array(5 + count * 322);
          const header = new DataView(batch.buffer);
          batch[0] = 0xa2;
          header.setUint32(1, binding);
          for (let i = 0; i < count; i++) {
            const item = queue.shift();
            header.setUint16(5 + i * 322, Math.max(1, Math.min(180, Math.floor(item.expires - now))));
            batch.set(item.frame.subarray(1), 7 + i * 322);
          }
          if (!send(batch, count)) return;
        } else {
          this._stats.panelMicBackpressure += 1;
        }
        schedule();
      };
      const processSamples = (samples, playbackTime) => {
        if (this._audioStream !== stream) return;
        if (!this._audioCurrent(socket)) {
          this._stopMic("Связь с микрофоном потеряна.");
          return;
        }
        if (!["ready", "active"].includes(this._micState) ||
            (panel ? !panelCurrent() : socket.bufferedAmount > 0)) {
          reset();
          return;
        }
        const now = performance.now();
        const lagMs = Math.max(0, (context.currentTime - playbackTime) * 1000);
        if (panel) {
          const stats = this._stats;
          stats.panelMicCallbacks += 1;
          stats.panelMicSamples += samples.length;
          stats.panelMicBlockMax = Math.max(stats.panelMicBlockMax, samples.length);
          stats.panelMicSampleRate = context.sampleRate;
          // Decimate for signal-level diagnostics without copying/audio storage.
          for (let i = 0; i < samples.length; i += 8) {
            const magnitude = Math.abs(samples[i]);
            if (!Number.isFinite(magnitude)) continue;
            stats.panelMicLevelN += 1;
            stats.panelMicLevelSq += magnitude * magnitude;
            stats.panelMicPeak = Math.max(stats.panelMicPeak, magnitude);
            if (magnitude >= 0.99) stats.panelMicClipped += 1;
            if (magnitude <= 0.001) stats.panelMicQuiet += 1;
          }
          if (lastCallback) stats.panelMicMaxGapMs = Math.max(stats.panelMicMaxGapMs, now - lastCallback);
          if (lagMs >= PANEL_MIC_MAX_AGE_MS) {
            stats.panelMicLateCallbacks += 1;
            // A capture discontinuity cannot invalidate completed fresh PCM
            // from the same authorized stream. The queue expires separately.
            resetCapture(true);
            return;
          }
          // Legacy WebView delivers 512-sample callbacks in bursts with up to
          // 131ms event-loop gaps and jittery scheduled playbackTime. Allow
          // that observation, while dropping incomplete samples on a real
          // longer discontinuity. Never flush completed frames on a gap.
          const clockGap = previousPlaybackTime === null ? 0 :
            (playbackTime - previousPlaybackTime - previousBlockSeconds) * 1000;
          stats.panelMicClockGapMaxMs = Math.max(stats.panelMicClockGapMaxMs, Math.abs(clockGap));
          if ((lastCallback && now - lastCallback > Math.max(180, previousBlockSeconds * 1000 + 80)) ||
              Math.abs(clockGap) > (worklet ? 1000 / context.sampleRate : 180)) resetCapture(true);
          previousPlaybackTime = playbackTime;
          previousBlockSeconds = samples.length / context.sampleRate;
          // Adjacent-sample jump power across vs within the hardware callback
          // boundary. No sampled values survive outside this capture closure.
          if (samples.length) {
            if (previousRaw !== null && Number.isFinite(samples[0])) {
              const delta = samples[0] - previousRaw;
              stats.panelMicRawBoundaryN += 1;
              stats.panelMicRawBoundarySq += delta * delta;
            }
            for (let i = 1; i < samples.length; i += 8) {
              const delta = samples[i] - samples[i - 1];
              if (!Number.isFinite(delta)) continue;
              stats.panelMicRawInteriorN += 1;
              stats.panelMicRawInteriorSq += delta * delta;
            }
            previousRaw = Number.isFinite(samples[samples.length - 1]) ? samples[samples.length - 1] : null;
            pcmBoundary = true;
          }
        } else {
          if (lagMs > 60) { reset(); return; }
          if (lastCallback && now - lastCallback > 60) reset();
        }
        lastCallback = now;
        for (const sample of samples) {
          // Weighted averaging resamples both integer and fractional ratios.
          const weight = Math.min(1, ratio - used);
          sum += sample * weight;
          used += weight;
          if (used < ratio) continue;
          const averaged = Math.max(-1, Math.min(1, sum / ratio));
          if (panel && Number.isFinite(averaged)) {
            const stats = this._stats;
            if (previousPcm !== null) {
              const delta = averaged - previousPcm;
              if (pcmBoundary) {
                stats.panelMicPcmBoundaryN += 1;
                stats.panelMicPcmBoundarySq += delta * delta;
              } else if (count % 8 === 0) {
                stats.panelMicPcmInteriorN += 1;
                stats.panelMicPcmInteriorSq += delta * delta;
              }
            }
            previousPcm = averaged;
            pcmBoundary = false;
          }
          if (panel && count % 8 === 0 && Number.isFinite(averaged)) {
            const magnitude = Math.abs(averaged);
            this._stats.panelMicPcmN += 1;
            this._stats.panelMicPcmSq += magnitude * magnitude;
            this._stats.panelMicPcmPeak = Math.max(this._stats.panelMicPcmPeak, magnitude);
          }
          pcm.setInt16(1 + count++ * 2, averaged * (averaged < 0 ? 32768 : 32767), true);
          used = 1 - weight;
          sum = sample * used;
          if (count < AUDIO_SAMPLES) continue;
          count = 0;
          if (panel) {
            this._stats.panelMicFramesMade += 1;
            if (queue.length >= PANEL_MIC_QUEUE_LIMIT) {
              queue.shift();
              this._stats.panelMicDropped += 1;
            }
            // Copy the reusable accumulator: subsequent samples must not
            // mutate queued frames. Expiry accounts for callback lateness.
            queue.push({frame: packet.slice(), expires: now + PANEL_MIC_MAX_AGE_MS - lagMs});
            this._stats.panelMicQueueMax = Math.max(this._stats.panelMicQueueMax, queue.length);
          } else if (!(socket.bufferedAmount > 0) && !send(packet)) return;
        }
        if (panel) {
          // Service an overdue transport deadline once. HA paces decoded frames.
          if (queue.length && timer !== null && nextSendAt > 0 && performance.now() >= nextSendAt) {
            clearTimeout(timer);
            timer = null;
            drain();
          } else schedule();
        }
      };
      if (worklet) {
        worklet.port.onmessage = ({data}) => {
          if (data?.type !== "block" || this._micProcessor !== worklet) return;
          // ACK stale generations too, but never handle their PCM. This keeps
          // total in-flight blocks at six even during rapid mute/unmute.
          if (data.generation !== workletGeneration || !workletEnabled) {
            worklet.port.postMessage({type: "ack", generation: data.generation, sequence: data.sequence});
            return;
          }
          if (!panelCurrent()) {
            if (this._micProcessor === worklet) this._stopMic("Связь с микрофоном потеряна.");
            return;
          }
          try {
            const stats = this._stats;
            stats.panelMicWorkletQuantum = Math.max(stats.panelMicWorkletQuantum, data.quantum);
            stats.panelMicWorkletDropped += data.dropped;
            stats.panelMicWorkletBoundaryN += data.boundaryN;
            stats.panelMicWorkletBoundarySq += data.boundarySq;
            stats.panelMicWorkletInteriorN += data.interiorN;
            stats.panelMicWorkletInteriorSq += data.interiorSq;
            processSamples(data.samples, data.startFrame / context.sampleRate);
          } catch (_) {
            this._stopMic("Микрофон недоступен.");
          } finally {
            if (workletEnabled && data.generation === workletGeneration) {
              worklet.port.postMessage({type: "ack", generation: data.generation, sequence: data.sequence});
            }
          }
        };
        worklet.onprocessorerror = () => {
          if (this._micProcessor === worklet) this._stopMic("Микрофон недоступен.");
        };
      } else {
        processor.onaudioprocess = event => processSamples(event.inputBuffer.getChannelData(0), event.playbackTime);
      }
      source.connect(processor);
      processor.connect(context.destination);
    }

    _playAudio(data) {
      const context = this._audioContext;
      const socket = this.liveSocket;
      if (data.byteLength !== 1 + AUDIO_SAMPLES * 2) return;
      this._stats.audioWsRxFrames += 1;
      if (!this._audioListening || context?.state !== "running" ||
          this._audioListenSocket !== socket || !this._audioCurrent(socket)) return;
      if (this.wallPanel) {
        if (this._compactAudioAllowed()) this._queuePanelAudio(data, context, socket);
        return;
      }
      const now = context.currentTime;
      const next = this._audioPlayAt || 0;
      if (next - now > 0.08) return;
      const start = next < now ? now + 0.025 : next;
      this._scheduleAudioFrame(data, context, socket, start);
    }

    _clearPanelAudioQueue() {
      const state = this._panelRxState;
      this._panelRxState = null;
      if (!state) return;
      if (state.timer !== null) clearTimeout(state.timer);
      state.queue.length = 0;
    }

    _queuePanelAudio(data, context, socket) {
      let state = this._panelRxState;
      if (!state || state.context !== context || state.socket !== socket) {
        this._clearPanelAudioQueue();
        state = this._panelRxState = {context, socket, queue: [], timer: null, lastArrival: null};
      }
      const queue = state.queue;
      const arrivedAt = performance.now();
      if (state.lastArrival !== null) {
        const gap = arrivedAt - state.lastArrival;
        this._stats.panelRxMaxGapMs = Math.max(this._stats.panelRxMaxGapMs, gap);
        if (gap > 60) this._stats.panelRxLongGaps += 1;
      }
      state.lastArrival = arrivedAt;
      if (queue.length >= PANEL_RX_QUEUE_LIMIT) {
        queue.shift();
        this._stats.panelRxDropped += 1;
      }
      queue.push({data, arrivedAt});
      this._stats.panelRxQueueMax = Math.max(this._stats.panelRxQueueMax, queue.length);
      this._drainPanelAudio(state);
    }

    _drainPanelAudio(state) {
      if (this._panelRxState !== state) return;
      if (state.timer !== null) clearTimeout(state.timer);
      state.timer = null;
      const {context, socket, queue} = state;
      if (this._audioContext !== context || this._audioListenSocket !== socket ||
          context.state !== "running" || !this._audioListening ||
          !this._audioCurrent(socket) || !this._compactAudioAllowed()) {
        this._stopPlayback();
        return;
      }
      const now = context.currentTime;
      const clock = performance.now();
      let next = this._audioPlayAt || 0;
      if (next <= now) {
        if (next > 0 && queue.length) this._stats.panelRxUnderruns += 1;
        next = now + PANEL_RX_START_SECONDS;
      }
      // Schedule on the audio clock, not the WebView event loop. A bounded
      // FIFO survives callback bursts while scheduled audio keeps playing.
      // Keep at most a short lead and drop stale input rather than catch up.
      while (queue.length) {
        const age = clock - queue[0].arrivedAt;
        if (age >= PANEL_RX_MAX_AGE_MS || age + (next - now) * 1000 > PANEL_RX_MAX_DELAY_MS) {
          queue.shift();
          this._stats.panelRxDropped += 1;
          continue;
        }
        if (next - now > PANEL_RX_LEAD_SECONDS + 1e-6) break;
        if (!this._scheduleAudioFrame(queue.shift().data, context, socket, next)) return;
        this._stats.panelRxScheduled += 1;
        next = this._audioPlayAt;
      }
      if (queue.length) {
        state.timer = setTimeout(() => this._drainPanelAudio(state),
          Math.max(5, (next - now - PANEL_RX_LEAD_SECONDS) * 1000));
      }
    }

    _scheduleAudioFrame(data, context, socket, start) {
      try {
        const pcm = new DataView(data, 1);
        const buffer = context.createBuffer(1, AUDIO_SAMPLES, AUDIO_RATE);
        const samples = buffer.getChannelData(0);
        for (let i = 0; i < samples.length; i++) samples[i] = pcm.getInt16(i * 2, true) / 32768;
        const source = context.createBufferSource();
        this._audioSources.add(source);
        source.buffer = buffer;
        source.connect(context.destination);
        source.onended = () => {
          if (!this._audioSources.delete(source)) return;
          source.disconnect();
          this._stats.audioPlaybackCompleted += 1;
          if (this._audioCurrent(socket) && this._audioRxMessage !== "Звук включён") {
            this._audioRxMessage = "Звук включён";
            this._syncControls();
          }
        };
        source.start(start);
        this._audioPlayAt = start + buffer.duration;
        return true;
      } catch (_) {
        this._stopPlayback("Ошибка воспроизведения звука.");
        return false;
      }
    }

    _stopPlayback(message = "") {
      ++this._playbackRequest;
      this._clearPanelAudioQueue();
      if (this._audioListenSocket) {
        this._audioCommand("unlisten", this._audioListenSocket);
        this._audioListenSocket = null;
      }
      this._audioListening = false;
      this._wallRxConfirmed = false;
      this._audioRxMessage = message;
      this._audioPlayAt = 0;
      for (const source of this._audioSources) {
        source.onended = null;
        source.disconnect();
        try {
          source.stop();
        } catch (_) {
          // A buffer source that failed before start is already disconnected.
        }
      }
      this._audioSources.clear();
      if (!this._audioStream && this._micState !== "pending" && !this._panelAnswerAudio) this._closeAudioContext();
      this._syncControls();
    }

    _stopMic(message = "", release = true) {
      ++this._audioRequest;
      this._micAwaitingReady = false;
      if (release && (this._audioStream || this._micState === "pending")) {
        this._audioCommand("release");
      }
      const stream = this._audioStream;
      this._audioStream = null;
      for (const track of stream?.getTracks() || []) track.stop();
      this._resetMicFrame?.();
      if (this._micProcessor) {
        this._micProcessor.onaudioprocess = null;
        if (this._panelMicWorkletSetEnabled) {
          this._micProcessor.onprocessorerror = null;
          this._micProcessor.port.onmessage = null;
          this._micProcessor.port.close();
        }
      }
      this._panelMicWorkletSetEnabled = null;
      this._micSource?.disconnect();
      this._micProcessor?.disconnect();
      this._micSource = this._micProcessor = this._resetMicFrame = null;
      this._micState = "off";
      this._micMessage = message;
      if (!this._audioListening && !this._panelAnswerAudio) this._closeAudioContext();
      this._syncControls();
    }

    _closeAudioContext() {
      const context = this._audioContext;
      this._audioContext = null;
      this._audioPlayAt = 0;
      if (context && context.state !== "closed") context.close().catch(() => {});
    }

    _stopAudio(message = "", notify = true) {
      this._cancelPanelAnswerAudio();
      if (notify && (this._audioListenSocket || this._audioStream || this._micState === "pending")) {
        this._audioCommand("off");
      }
      this._audioListenSocket = null;
      this._stopPlayback(message);
      this._stopMic("", false);
    }

    _audioStatus(message) {
      if (message.call_phase) this._setCallPhase(message.call_phase);
      if (typeof message.hangup === "boolean") {
        this._callControl = message.hangup;
        this._hangupAvailable = this._embedded &&
          (!this._hass?.comelitMiniApp || this._hass.comelitPanel) &&
          this._selectedCamera()?.kind === "intercom_entrance" && message.hangup;
      }
      const binding = Number.isInteger(message.binding) ? message.binding : null;
      const bindingChanged = binding !== this._micBinding;
      this._micBinding = binding;
      this._audioTx = message.tx === true && binding !== null;
      if (this._compactControls && this._audioListenSocket && this._audioListening && message.subscribed !== undefined) {
        this._wallRxConfirmed = message.subscribed === true && message.rx === "ready";
      }
      if (this._audioListenSocket && this._audioListening && message.rx === "unavailable") {
        this._stopPlayback("Звук недоступен.");
      }
      if (message.mic === "busy") {
        this._cancelPanelAnswerMic(this._panelAnswerAudio, "Микрофон уже используется в другом окне.");
        this._stopMic("Микрофон уже используется в другом окне.", false);
      } else if (message.mic === "unavailable" ||
                 ((!this._audioTx || bindingChanged) &&
                   (this._audioStream || this._micState === "pending"))) {
        if (message.mic === "unavailable" && this._callPhase === "in_call")
          this._cancelPanelAnswerMic(this._panelAnswerAudio, "Передача звука недоступна.");
        this._stopMic("Передача звука недоступна.", false);
      } else if (this._audioStream && message.mic === "ready" && this._micState === "pending" &&
                 this._micAwaitingReady) {
        this._micAwaitingReady = false;
        this._micState = "ready";
        if (this._compactControls) for (const track of this._audioStream.getAudioTracks()) track.enabled = true;
        this._panelMicWorkletSetEnabled?.(true);
        this._micMessage = "Микрофон готов";
      } else if (this._audioStream && message.mic === "muted" && this._micState === "muted") {
        this._micMessage = "Микрофон выключен";
      }
      this._commitPanelAnswerAudio();
      this._syncControls();
    }

    _clearCanvas() {
      const status = this.shadowRoot?.querySelector("[data-wall-video-status]");
      if (status) { status.hidden = false; status.textContent = "Видео приостановлено"; }
      const canvas = this.shadowRoot?.querySelector("[data-canvas]");
      canvas?.getContext("2d")?.clearRect(0, 0, canvas.width, canvas.height);
    }

    close() {
      this._stop("disconnect", false);
    }

    _maybeAutoStart() {
      if (
        !this._embedded ||
        !this._autoStart ||
        this._autoStartQueued ||
        this._autoStartConsumed ||
        this._running ||
        !this.isConnected ||
        !this._hass ||
        !safeEntityId(this._selected)
      ) {
        return;
      }
      this._autoStartQueued = true;
      queueMicrotask(() => {
        this._autoStartQueued = false;
        if (
          this._embedded &&
          this._autoStart &&
          !this._autoStartConsumed &&
          !this._running &&
          this.isConnected &&
          this._hass &&
          safeEntityId(this._selected)
        ) {
          this._autoStartConsumed = true;
          this._start();
        }
      });
    }

    _notifyEmbeddedTerminal(reason) {
      if (!this._embedded || this._terminalNotified) {
        return;
      }
      this._terminalNotified = true;
      this.dispatchEvent(new CustomEvent("comelit-webcodecs-terminal", {
        bubbles: true,
        composed: true,
        detail: {
          reason: String(reason || "unknown"),
          frames: this._stats.frames,
          error: this._stats.error,
        },
      }));
    }

    _cameraId(camera) {
      return safeEntityId(camera?.entityId || camera?.entity_id);
    }

    _cameraName(camera) {
      const entityId = this._cameraId(camera);
      return String(
        camera?.name ||
        this._hass?.states?.[entityId]?.attributes?.friendly_name ||
        entityId,
      );
    }

    _selectedCamera() {
      return this._cameras.find((camera) => this._cameraId(camera) === this._selected);
    }

    _attachedTerminalReason(reason) {
      const selectedCamera = this._selectedCamera();
      if (!this._embedded || selectedCamera?.kind !== "intercom_entrance") {
        return reason;
      }
      const code = String(reason || "unknown");
      if (code.startsWith("attached_webcodecs_")) {
        return code;
      }
      if (code === "codec_unsupported" || code === "webcodecs_unavailable") {
        return "attached_webcodecs_browser_unsupported";
      }
      if (code === "decoder_error" || code === "protocol_mismatch") {
        return "attached_webcodecs_decoder_init_failed";
      }
      if (code === "ws_closed" || code === "ws_error" || code === "startup_timeout") {
        return "attached_webcodecs_transport_closed";
      }
      if (code === "backlog_exceeded" || code === "decode_backlog") {
        return "attached_webcodecs_backlog_exceeded";
      }
      if (code === "session_limit") {
        return "attached_webcodecs_session_limit";
      }
      if (code === "source_open_failed" || code === "source_not_h264_rtsp") {
        return "attached_webcodecs_source_failed";
      }
      return code;
    }

    _cameraListFingerprint(cameras) {
      return cameras
        .map((camera) => (
          this._cameraId(camera) +
          "\u0000" +
          this._cameraName(camera) +
          "\u0000" +
          String(camera?.kind || "ordinary")
        ))
        .join("\u0001");
    }

    _newStats() {
      return {
        startedAt: 0,
        wsOpenAt: null,
        intercomMediaReadyAt: null,
        intercomMediaReadyServerMs: null,
        sourceOpenAt: null,
        firstSourcePacketAt: null,
        sourceOpenServerMs: null,
        firstSourcePacketServerMs: null,
        firstBinaryAt: null,
        firstDecodedAt: null,
        firstReceiveAt: null,
        firstPts: null,
        firstSourceElapsedUs: null,
        firstSendElapsedUs: null,
        codec: "n/a",
        units: 0,
        frames: 0,
        keyframes: 0,
        gaps: 0,
        lastSequence: 0,
        maxDecodeQueue: 0,
        decodeMs: [],
        receiveToDrawMs: [],
        interarrivalMs: [],
        sourcePtsDriftMs: [],
        serverQueueDriftMs: [],
        transportDriftMs: [],
        lastReceiveAt: null,
        codedSize: "n/a",
        visibleSize: "n/a",
        displaySize: "n/a",
        backlogStop: false,
        stopReason: "n/a",
        zeroTranscode: null,
        sourceKind: "n/a",
        comelitEntranceOpen: false,
        comelitMediaStarted: false,
        attachedWebCodecs: false,
        audioScope: null,
        audioWsRxFrames: 0,
        audioPlaybackCompleted: 0,
        audioMicWsFrames: 0,
        panelAudioContext: "0,0,0",
        panelMicCallbacks: 0, panelMicSamples: 0, panelMicBlockMax: 0,
        panelMicSampleRate: 0, panelMicMaxGapMs: 0, panelMicLateCallbacks: 0,
        panelMicCaptureMode: "none", panelMicWorkletQuantum: 0, panelMicWorkletDropped: 0,
        panelMicWorkletBoundaryN: 0, panelMicWorkletBoundarySq: 0,
        panelMicWorkletInteriorN: 0, panelMicWorkletInteriorSq: 0,
        panelMicFramesMade: 0, panelMicDropped: 0, panelMicBackpressure: 0, panelMicQueueMax: 0,
        panelMicCleared: 0, panelMicPartialDiscarded: 0, panelMicCaptureResets: 0, panelMicClockGapMaxMs: 0,
        panelMicSettings: "-1,-1,-1,0,0", panelMicLevelN: 0, panelMicLevelSq: 0, panelMicPeak: 0,
        panelMicClipped: 0, panelMicQuiet: 0, panelMicPcmN: 0, panelMicPcmSq: 0, panelMicPcmPeak: 0,
        panelMicRawBoundaryN: 0, panelMicRawBoundarySq: 0, panelMicRawInteriorN: 0, panelMicRawInteriorSq: 0,
        panelMicPcmBoundaryN: 0, panelMicPcmBoundarySq: 0, panelMicPcmInteriorN: 0, panelMicPcmInteriorSq: 0,
        panelRxScheduled: 0, panelRxDropped: 0, panelRxQueueMax: 0, panelRxUnderruns: 0,
        panelRxMaxGapMs: 0, panelRxLongGaps: 0,
        unsupported: false,
        error: null,
      };
    }

    _render() {
      if (!this.shadowRoot) {
        return;
      }
      const options = this._cameras.map((camera) => {
        const entityId = this._cameraId(camera);
        const name = this._cameraName(camera);
        return `<option value="${entityId}" ${entityId === this._selected ? "selected" : ""}>${name}</option>`;
      }).join("");
      if (this._embedded && (this._compactControls || this.panelSurveillance)) {
        this.shadowRoot.innerHTML = `<style>:host {display:block;position:relative;width:100%;height:100%;min-height:0} canvas {display:block;width:100%;height:100%;object-fit:contain;background:#080e16;border-radius:12px} [data-wall-video-status] {position:absolute;inset:0;display:grid;place-items:center;padding:12px;text-align:center;color:#b7c5d5;font-size:15px;pointer-events:none} [data-wall-video-status][hidden] {display:none}</style><canvas data-canvas width="1280" height="720"></canvas><span data-wall-video-status role="status">Подключение камеры…</span>`;
        this._rendered = true;
        this._syncControls();
        return;
      }
      if (this._embedded) {
        this.shadowRoot.innerHTML = `
          <style>
            :host { display: block; min-width: 0; }
            * { box-sizing: border-box; }
            .embedded-shell {
              display: grid;
              grid-template-columns: var(--comelit-intercom-video-columns, minmax(0, 1fr));
              align-items: start;
              gap: 4px;
              width: 100%;
              min-width: 0;
            }
            canvas {
              display: block;
              width: 100%;
              height: clamp(72px, calc(48vh - 122px), 440px);
              object-fit: contain;
              background: #000;
              border-radius: 10px;
            }
            @media (max-height: 540px) {
              canvas { height: clamp(72px, 18vh, 92px); }
              .embedded-actions button { flex: 1 1 0; overflow-wrap: anywhere; }
            }
            .embedded-status {
              min-height: 20px;
              color: var(--secondary-text-color, #4b5563);
              font-size: 0.9rem;
              overflow-wrap: anywhere;
            }
            .embedded-actions {
              grid-column: 1 / -1;
              display: flex;
              flex-wrap: wrap;
              gap: 4px;
            }
            .embedded-actions button {
              min-width: 44px;
              min-height: 44px;
              font: inherit;
            }
            [data-audio-controls]:not([hidden]) { display: contents; }
            .embedded-status [role="status"]:not([hidden]):not(:empty) { display: block; }
            .embedded-status [role="status"]:empty { display: none; }
          </style>
          <div class="embedded-shell">
            <canvas data-canvas width="1280" height="720"></canvas>
            <div class="embedded-status">
              Статус: <b data-status>${this._running ? "подключение" : "ожидание"}</b>
              <span role="status" data-audio-status hidden></span>
              <span role="status" data-answer-status hidden></span>
              <span role="status" data-hangup-status hidden></span>
            </div>
            <div class="embedded-actions">
              <div data-audio-controls hidden>
                <button type="button" data-listen aria-pressed="false">Включить звук</button>
                <button type="button" data-mic>Включить микрофон</button>
              </div>
              <button type="button" data-answer hidden>Ответить</button>
              <button type="button" data-hangup hidden>Завершить вызов</button>
            </div>
          </div>
        `;
        this.shadowRoot.querySelector("[data-listen]").addEventListener(
          "click", () => this._listenAudio()
        );
        this.shadowRoot.querySelector("[data-mic]").addEventListener(
          "click", () => this._toggleMic()
        );
        this.shadowRoot.querySelector("[data-answer]").addEventListener(
          "click", () => this._requestAnswer()
        );
        this.shadowRoot.querySelector("[data-hangup]").addEventListener(
          "click", () => this._requestHangup()
        );
        this._rendered = true;
        this._syncControls();
        return;
      }
      this.shadowRoot.innerHTML = `
        <style>
          :host { display: block; min-width: 0; }
          * { box-sizing: border-box; }
          .panel { display: grid; gap: 12px; }
          .toolbar { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 8px; align-items: center; }
          select, button { min-height: 40px; font: inherit; border-radius: 8px; border: 1px solid var(--divider-color, #d1d5db); }
          select { width: 100%; min-width: 0; padding: 0 10px; background: var(--card-background-color, #fff); color: var(--primary-text-color, #111827); }
          button { padding: 0 12px; background: var(--secondary-background-color, #f3f4f6); color: var(--primary-text-color, #111827); cursor: pointer; }
          button.primary { background: var(--primary-color, #2563eb); color: var(--text-primary-color, #fff); border-color: var(--primary-color, #2563eb); }
          button:disabled { opacity: 0.45; cursor: default; }
          canvas { display: block; width: 100%; aspect-ratio: 16 / 9; background: #000; border-radius: 8px; }
          .status { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 8px; color: var(--secondary-text-color, #4b5563); font-size: 0.9rem; }
          .notice { padding: 12px; border-radius: 8px; background: var(--secondary-background-color, #f3f4f6); color: var(--secondary-text-color, #4b5563); }
          pre { max-height: 340px; overflow: auto; white-space: pre-wrap; margin: 0; padding: 12px; border-radius: 8px; background: #111827; color: #f9fafb; font-size: 0.82rem; }
        </style>
        <div class="panel">
          ${this._cameras.length ? `
            <div class="toolbar">
              <select data-camera ${this._running ? "disabled" : ""}>${options}</select>
              <button class="primary" data-start ${this._running ? "disabled" : ""}>Запустить тест</button>
              <button data-stop ${this._running ? "" : "disabled"}>Остановить</button>
            </div>
            <canvas data-canvas width="1280" height="720"></canvas>
            <div class="status">
              <span>Статус: <b data-status>${this._running ? "идёт тест" : "ожидание"}</b></span>
              <span>Кодек: <b data-codec>${this._stats.codec}</b></span>
              <span>AU: <b data-units>${this._stats.units}</b></span>
              <span>Кадры: <b data-frames>${this._stats.frames}</b></span>
              <span>Очередь: <b data-queue>${this._stats.maxDecodeQueue}</b></span>
            </div>
            <pre data-result>${this._stats.finalBlock || ""}</pre>
          ` : '<div class="notice">В Mini App нет доступных камер для теста WebCodecs.</div>'}
        </div>
      `;
      this.shadowRoot.querySelector("[data-camera]")?.addEventListener("change", (event) => {
        this._selected = safeEntityId(event.target.value);
      });
      this.shadowRoot.querySelector("[data-start]")?.addEventListener("click", () => this._start());
      this.shadowRoot.querySelector("[data-stop]")?.addEventListener("click", () => this._stop("manual_stop", true));
      this._rendered = true;
      this._syncControls();
    }

    _syncControls() {
      if (this._compactControls) this.dispatchEvent(new CustomEvent("comelit-wall-controls"));
      const audio = this.shadowRoot?.querySelector("[data-audio-controls]");
      if (audio) {
        audio.hidden = !this._running || !this._audioAvailable;
        const listen = audio.querySelector("[data-listen]");
        listen.disabled = this._presentationBlocked || this._hangupAttempted;
        listen.textContent = this._audioListening ? "Выключить звук" : "Включить звук";
        listen.setAttribute("aria-pressed", String(Boolean(this._audioListening)));
        const mic = audio.querySelector("[data-mic]");
        mic.hidden = !this._audioTalk;
        mic.disabled = !this._audioTx || this._micState === "pending" ||
          this._presentationBlocked || this._hangupAttempted;
        mic.textContent = this._micState === "muted" ? "Включить микрофон"
          : this._audioStream ? "Выключить микрофон" : "Включить микрофон";
        const status = this.shadowRoot.querySelector("[data-audio-status]");
        status.hidden = audio.hidden;
        status.textContent =
          [this._audioRxMessage, this._micMessage].filter(Boolean).join(" · ");
      }
      const answer = this.shadowRoot?.querySelector("[data-answer]");
      if (answer) {
        answer.hidden = !this._running || this._callPhase !== "ringing";
        answer.disabled = Boolean(this._presentationBlocked || this._answerAttempted ||
          this._hangupAttempted);
        const status = this.shadowRoot.querySelector("[data-answer-status]");
        status.hidden = !this._answerMessage;
        status.textContent = this._answerMessage || "";
      }
      const hangup = this.shadowRoot?.querySelector("[data-hangup]");
      if (hangup) {
        hangup.hidden = !this._running || !this._hangupAvailable;
        hangup.disabled = Boolean(this._presentationBlocked || this._hangupAttempted);
        const status = this.shadowRoot.querySelector("[data-hangup-status]");
        status.hidden = !this._hangupMessage;
        status.textContent = this._hangupMessage || "";
      }
      const select = this.shadowRoot?.querySelector("[data-camera]");
      if (select) {
        select.disabled = this._running;
        if (!this._running && this._selected && select.value !== this._selected) {
          select.value = this._selected;
        }
      }
      const start = this.shadowRoot?.querySelector("[data-start]");
      if (start) {
        start.disabled = this._running;
      }
      const stop = this.shadowRoot?.querySelector("[data-stop]");
      if (stop) {
        stop.disabled = !this._running;
      }
    }

    _setStatus(text) {
      const status = this.shadowRoot?.querySelector("[data-status]");
      if (status) {
        status.textContent = text;
      }
    }

    _refreshCounters() {
      for (const [selector, value] of [
        ["[data-codec]", this._stats.codec],
        ["[data-units]", this._stats.units],
        ["[data-frames]", this._stats.frames],
        ["[data-queue]", this._stats.maxDecodeQueue],
      ]) {
        const node = this.shadowRoot?.querySelector(selector);
        if (node) {
          node.textContent = String(value);
        }
      }
    }

    async _start() {
      if (this._running) {
        return;
      }
      const entityId = safeEntityId(this._selected);
      if (!entityId) {
        return;
      }
      if (!this._independentVideo && (!("VideoDecoder" in globalThis) || !("EncodedVideoChunk" in globalThis))) {
        this._stats = this._newStats();
        this._stats.error = "webcodecs_unavailable";
        const reason = this._attachedTerminalReason("webcodecs_unavailable");
        this._emitFinal(reason);
        this._notifyEmbeddedTerminal(reason);
        return;
      }
      const generation = ++this._runGeneration;
      this._appExitPromise = null;
      this._finishAppExit = null;
      this._audioAvailable = false;
      this._audioTalk = false;
      this._audioTx = false;
      this._micBinding = null;
      this._callPhase = null;
      this._answerAttempted = false;
      this._answerMessage = "";
      this._hangupAvailable = false;
      this._callControl = false;
      this._hangupAttempted = false;
      this._hangupConfirmed = false;
      this._hangupSettled = false;
      this._hangupMessage = "";
      this._running = true;
      this._finalEmitted = false;
      this._terminalNotified = false;
      this._stats = this._newStats();
      this._pendingReceives = [];
      this._pendingDecodeStarts = [];
      this._pendingBinary = [];
      this._helloReceived = false;
      this._videoFailed = false;
      this._videoIndependentAdmitted = false;
      this._videoRetryGeneration = 0;
      this._videoRetryPending = false;
      this._videoLastDecodedAt = null;
      this._videoWaitingKey = false;
      this._videoConfig = null;
      this._videoGeneration = 0;
      this._stats.startedAt = performance.now();
      const result = this.shadowRoot?.querySelector("[data-result]");
      if (result) {
        result.textContent = "";
        result.scrollTop = 0;
      }
      this._syncControls();
      this._refreshCounters();
      this._setStatus("подключение");

      if (this._embedded) {
        this._timer = setTimeout(() => {
          if (this._running && !this._stats.firstDecodedAt) {
            this._stats.error = "startup_timeout";
            this._videoFailure("startup_timeout");
          }
        }, EMBEDDED_STARTUP_TIMEOUT_MS);
      } else {
        this._timer = setTimeout(
          () => this._stop("duration_60s", true),
          CANARY_MS,
        );
      }

      const scheme = location.protocol === "https:" ? "wss:" : "ws:";
      let socket;
      try {
        let path = `/api/comelit/miniapp/camera/${encodeURIComponent(entityId)}/webcodecs`;
        if (this._embedded && this._hass?.comelitMiniApp && this._hass?.comelitPanel &&
            this._selectedCamera()?.kind === "intercom_entrance") {
          path += "?decoder_seed=idr-v1";
        }
        if (this._independentVideo) path += (path.includes("?") ? "&" : "?") + "av_independent=1";
        if (this._selectedCamera()?.kind === "intercom_entrance" && !this._hass.comelitMiniApp) {
          const endpoint = `/api/comelit/entrance/${encodeURIComponent(entityId)}/webcodecs`;
          const signed = await this._hass.callWS({
            type: "auth/sign_path", path: endpoint, expires: 10,
          });
          if (generation !== this._runGeneration || !this.isConnected) {
            return;
          }
          path = signed.path;
        }
        if (this._presentationBlocked) {
          this._stop("ws_closed", true);
          return;
        }
        socket = new WebSocket(`${scheme}//${location.host}${path}`);
      } catch (_) {
        if (generation === this._runGeneration) {
          this._stop("ws_error", true);
        }
        return;
      }
      socket.binaryType = "arraybuffer";
      this._socket = socket;
      socket.onopen = () => {
        if (socket !== this._socket) return;
        if (this._presentationBlocked) {
          this._stop("ws_closed", true);
          return;
        }
        this._stats.wsOpenAt = performance.now();
        const command = {type: "webcodecs", value: "h264"};
        if (this.eventId) command.event_id = this.eventId;
        socket.send(JSON.stringify(command));
        this._setStatus("ожидание источника");
      };
      socket.onerror = () => {
        if (socket !== this._socket) return;
        this._stats.error = "ws_error";
        this._stop("ws_error", true);
      };
      socket.onclose = () => {
        if (socket === this._socket && this._running) {
          this._stop("ws_closed", true);
        }
      };
      socket.onmessage = (event) => {
        if (socket !== this._socket) return;
        if (typeof event.data === "string") {
          this._handleText(event.data, socket);
          return;
        }
        if (event.data instanceof ArrayBuffer && event.data.byteLength && new Uint8Array(event.data, 0, 1)[0] === AUDIO_V1) {
          this._playAudio(event.data);
        } else {
          this._handleBinary(event.data);
        }
      };
    }

    _readDecoderSeed(message) {
      if (!Object.prototype.hasOwnProperty.call(message, "decoder_seed")) return null;
      if (!(this._embedded && this._hass?.comelitMiniApp && this._hass?.comelitPanel &&
          this._selectedCamera()?.kind === "intercom_entrance" && (this._stats.attachedWebCodecs || this._stats.viewerFanout)) ||
          typeof message.decoder_seed !== "string" ||
          message.decoder_seed.length > Math.ceil(MAX_DECODER_SEED_BYTES / 3) * 4)
        throw new Error("invalid_decoder_seed");
      const seed = Uint8Array.from(atob(message.decoder_seed), c => c.charCodeAt(0));
      if (!seed.length || seed.length > MAX_DECODER_SEED_BYTES) throw new Error("invalid_decoder_seed");
      return seed;
    }

    async _configureVideo(config, seed, socket) {
      const generation = ++this._videoGeneration;
      const hasSeed = seed !== null;
      let decoder;
      try {
        const support = await VideoDecoder.isConfigSupported(config);
        if (socket !== this._socket || generation !== this._videoGeneration) return;
        if (!support.supported) {
          this._stats.unsupported = true;
          this._stats.error = "codec_unsupported";
          this._videoFailure("codec_unsupported");
          return;
        }
        decoder = new VideoDecoder({
          output: (frame) => {
            if (socket === this._socket && decoder === this._decoder &&
                !(hasSeed && frame.timestamp === DECODER_SEED_TIMESTAMP)) {
              this._drawFrame(frame);
            } else {
              frame.close();
            }
          },
          error: () => {
            if (socket !== this._socket || decoder !== this._decoder) return;
            this._stats.error = "decoder_error";
            this._videoFailure("decoder_error");
          },
        });
        this._decoder = decoder;
        decoder.configure(config);
      } catch (_) {
        if (socket !== this._socket || generation !== this._videoGeneration) return;
        this._stats.unsupported = true;
        this._stats.error = "codec_unsupported";
        this._videoFailure("codec_unsupported");
        return;
      }
      if (seed) {
        try {
          // Do not wait for seed output or flush: Android may buffer the
          // single IDR and flush would require a new true key picture.
          decoder.decode(new EncodedVideoChunk({
            type: "key", timestamp: DECODER_SEED_TIMESTAMP, data: seed,
          }));
          seed = null;
        } catch (_) {
          this._stats.error = "decoder_error";
          this._videoFailure("decoder_error");
          return;
        }
      }
      for (const data of this._pendingBinary.splice(0)) {
        this._handleBinary(data);
      }
      this._refreshCounters();
      return;
    }

    async _handleText(raw, socket) {
      let message;
      try {
        message = JSON.parse(raw);
      } catch (_) {
        this._stats.error = "invalid_json";
        this._stop("invalid_json", true);
        return;
      }
      if (message.type === "audio" && message.v === 1 && this._audioAvailable) {
        this._audioStatus(message);
        return;
      }
      if (message.type === "app_exit_result") {
        this._finishAppExit?.(message.released === true);
        return;
      }
      if (message.type === "answer_result" && this._answerAttempted) {
        if (this._compactControls && this._panelAnswerAudio) {
          if (message.accepted === true) {
            this._panelAnswerAudio.accepted = true;
            this._commitPanelAnswerAudio();
          } else {
            this._cancelPanelAnswerAudio();
            this._answerMessage = "Ответ в этом приложении не подтверждён.";
          }
          this._syncControls();
        }
        if (message.accepted !== true && this._callPhase === "ringing") {
          this._answerMessage = "Ответ на вызов не подтверждён.";
          this._syncControls();
        }
        return;
      }
      if (message.type === "hangup_result" && this._finishAppExit) {
        this._finishAppExit(message.released === true);
        return;
      }
      if (message.type === "hangup_result" && this._hangupAttempted) {
        this._hangupSettled = true;
        this._hangupConfirmed = message.released === true;
        this._hangupMessage = this._hangupConfirmed
          ? "Вызов завершён." : "Завершение вызова не подтверждено.";
        this._syncControls();
        return;
      }
      if (message.type === "hello") {
        if (this._helloReceived || Number(message.protocol) !== PROTOCOL_VERSION) {
          this._stats.error = "protocol_mismatch";
          this._stop("protocol_mismatch", true);
          return;
        }
        this._helloReceived = true;
        this._stats.codec = String(message.codec || "n/a");
        if (Object.prototype.hasOwnProperty.call(message, "zero_transcode")) {
          this._stats.zeroTranscode = message.zero_transcode === true;
        }
        this._stats.sourceKind = String(message.source_kind || "n/a");
        this._stats.comelitEntranceOpen = message.comelit_entrance_open === true;
        this._stats.comelitMediaStarted = message.comelit_media_started === true;
        this._stats.attachedWebCodecs = message.attached_webcodecs === true;
        this._stats.viewerFanout = message.viewer_fanout === true;
        const config = {
          codec: this._stats.codec,
          optimizeForLatency: true,
        };
        // A seed is a real historical IDR from this same attached call, not a
        // frame for display. Only the opted-in panel path may consume it.
        let seed;
        try { seed = this._readDecoderSeed(message); }
        catch (_) {
          this._stats.error = "decoder_error";
          this._stop(this._attachedTerminalReason("decoder_error"), true);
          return;
        }
        this._videoConfig = config;
        if (!this._videoFailed && !this._videoRetryPending) await this._configureVideo(config, seed, socket);
        return;
      }
      if (message.type === "intercom_media_ready") {
        this._videoIndependentAdmitted = this._independentVideo && message.av_independent === true;
        this._audioAvailable = this._embedded && message.audio === 1;
        if (this._audioAvailable && typeof message.audio_scope === "string" &&
            /^[ap][0-9]{1,20}$/.test(message.audio_scope)) {
          this._stats.audioScope = message.audio_scope;
        }
        this._audioTalk = this._audioAvailable && message.talk === true;
        this._micBinding = Number.isInteger(message.binding) ? message.binding : null;
        this._audioTx = this._audioTalk && message.audio_tx === true && this._micBinding !== null;
        if (this._audioAvailable && message.call_phase) this._setCallPhase(message.call_phase);
        this._callControl = message.hangup === true;
        this._hangupAvailable = this._embedded &&
          (!this._hass?.comelitMiniApp || this._hass.comelitPanel) &&
          this._selectedCamera()?.kind === "intercom_entrance" && this._callControl;
        this._commitPanelAnswerAudio();
        this._syncControls();
        if (message.viewer_activity === true) {
          this._startViewerActivity(socket);
        }
        if (this._stats.intercomMediaReadyAt === null) {
          this._stats.intercomMediaReadyAt = performance.now();
          const elapsed = Number(message.server_elapsed_ms);
          this._stats.intercomMediaReadyServerMs = Number.isFinite(elapsed)
            ? elapsed
            : null;
          this._stats.comelitEntranceOpen = true;
          this._stats.comelitMediaStarted = true;
          this._stats.sourceKind = "comelit_entrance_rtp";
        }
        this._setStatus("Comelit media готова");
        if (this._independentVideo && (!("VideoDecoder" in globalThis) || !("EncodedVideoChunk" in globalThis)))
          this._videoFailure("webcodecs_unavailable");
        return;
      }
      if (message.type === "source_open") {
        if (this._stats.sourceOpenAt === null) {
          this._stats.sourceOpenAt = performance.now();
          const elapsed = Number(message.server_elapsed_ms);
          this._stats.sourceOpenServerMs = Number.isFinite(elapsed) ? elapsed : null;
        }
        this._setStatus("источник открыт");
        return;
      }
      if (message.type === "source_packet") {
        if (this._stats.firstSourcePacketAt === null) {
          this._stats.firstSourcePacketAt = performance.now();
          const elapsed = Number(message.server_elapsed_ms);
          this._stats.firstSourcePacketServerMs = Number.isFinite(elapsed) ? elapsed : null;
        }
        this._setStatus("получение H.264");
        return;
      }
      if (message.type === "session_closing") {
        this._setStatus("Сессия завершается");
        return;
      }
      if (message.type === "video_retry_ready" && this._videoIndependentAdmitted) {
        if (!this._videoRetryPending || message.generation !== this._videoRetryGeneration) return;
        if (!this._videoConfig || !this._helloReceived) {
          this._stop("protocol_mismatch", true);
          return;
        }
        let seed;
        try { seed = this._readDecoderSeed(message); }
        catch (_) {
          this._stop(this._attachedTerminalReason("decoder_error"), true);
          return;
        }
        this._videoRetryPending = false;
        await this._configureVideo(this._videoConfig, seed, socket);
        return;
      }
      if (message.type === "video_unavailable" && this._videoIndependentAdmitted) {
        if ((message.generation ?? 0) !== this._videoRetryGeneration) return;
        // A pause acknowledgement may arrive after an explicit local retry.
        // That acknowledgement never represents a new source failure.
        if (message.code !== "video_paused") this._videoFailure("source_open_failed", false);
        return;
      }
      if (message.type === "error") {
        this._stats.error = String(message.code || "ws_error");
        if (this._stats.error === "session_cleanup_timeout") {
          this._stop("session_cleanup_timeout", false);
          this._setStatus("Не удалось дождаться завершения сессии");
          return;
        }
        this._stop(this._attachedTerminalReason(this._stats.error), true);
        return;
      }
      if (message.type === "eos") {
        this._stop(String(message.reason || "eos"), true);
      }
    }

    _handleBinary(data) {
      if (!this._independentVideo && !this._decoder) {
        if (this._running && this._pendingBinary.length < 16) this._pendingBinary.push(data);
        return;
      }
      let parsed;
      try {
        parsed = parseFrame(data);
      } catch (error) {
        this._stats.error = error instanceof Error ? error.message : "malformed_frame";
        this._stop(this._stats.error, true);
        return;
      }
      if (this._videoFailed || this._videoRetryPending) return;
      if (!this._decoder) {
        if (this._running && this._pendingBinary.length < 16) this._pendingBinary.push(data);
        return;
      }
      if (this._videoWaitingKey) {
        if (parsed.type !== "key") return;
        this._videoWaitingKey = false;
      }
      const now = performance.now();
      if (!this._stats.firstBinaryAt) {
        this._stats.firstBinaryAt = now;
      }
      if (this._stats.lastReceiveAt !== null) {
        this._stats.interarrivalMs.push(now - this._stats.lastReceiveAt);
      }
      this._stats.lastReceiveAt = now;
      if (this._stats.firstReceiveAt === null) {
        this._stats.firstReceiveAt = now;
      }
      if (parsed.ptsValid && this._stats.firstPts === null) {
        this._stats.firstPts = parsed.pts;
      }
      if (this._stats.firstSourceElapsedUs === null) {
        this._stats.firstSourceElapsedUs = parsed.sourceElapsedUs;
      }
      if (this._stats.firstSendElapsedUs === null) {
        this._stats.firstSendElapsedUs = parsed.sendElapsedUs;
      }
      const arrivalElapsed = now - this._stats.firstReceiveAt;
      const sourceElapsed =
        (parsed.sourceElapsedUs - this._stats.firstSourceElapsedUs) / 1000;
      const sendElapsed =
        (parsed.sendElapsedUs - this._stats.firstSendElapsedUs) / 1000;
      if (parsed.ptsValid && this._stats.firstPts !== null) {
        const mediaElapsed = (parsed.pts - this._stats.firstPts) / 1000;
        this._stats.sourcePtsDriftMs.push(sourceElapsed - mediaElapsed);
      }
      this._stats.serverQueueDriftMs.push(sendElapsed - sourceElapsed);
      this._stats.transportDriftMs.push(arrivalElapsed - sendElapsed);
      if (this._stats.lastSequence && parsed.sequence !== this._stats.lastSequence + 1) {
        this._stats.gaps += 1;
      }
      this._stats.lastSequence = parsed.sequence;
      this._stats.units += 1;
      if (parsed.type === "key") {
        this._stats.keyframes += 1;
      }
      this._pendingReceives.push(now);
      this._pendingDecodeStarts.push(now);
      try {
        this._decoder.decode(new EncodedVideoChunk({
          type: parsed.type,
          timestamp: parsed.ptsValid ? parsed.pts : 0,
          data: parsed.payload,
        }));
      } catch (_) {
        this._stats.error = "decoder_error";
        this._videoFailure("decoder_error");
        return;
      }
      this._stats.maxDecodeQueue = Math.max(
        this._stats.maxDecodeQueue,
        this._decoder.decodeQueueSize || 0,
      );
      this._checkBacklog();
      this._refreshCounters();
    }

    _checkBacklog() {
      const queue = this._decoder?.decodeQueueSize || 0;
      if (queue <= MAX_DECODE_QUEUE) {
        this._backlogSince = null;
        return;
      }
      if (this._backlogSince === null) {
        this._backlogSince = performance.now();
        return;
      }
      if (performance.now() - this._backlogSince > BACKLOG_STALL_MS) {
        this._stats.backlogStop = true;
        this._stats.error = "BACKLOG_STOP=true";
        this._videoFailure("decode_backlog");
      }
    }

    _drawFrame(frame) {
      const now = performance.now();
      if (!this._stats.firstDecodedAt) this._stats.firstDecodedAt = now;
      if (this._videoIndependentAdmitted && this._stats.error) {
        this._stats.error = null;
        this._stats.unsupported = false;
      }
      if (this._videoIndependentAdmitted) {
        const firstAfterStart = !Number.isFinite(this._videoLastDecodedAt);
        this._videoLastDecodedAt = now;
        if (firstAfterStart || !this._timer) this._armVideoTimeout(this._socket);
      } else if (this._embedded && this._timer) {
        clearTimeout(this._timer);
        this._timer = null;
      }
      const canvas = this.shadowRoot?.querySelector("[data-canvas]");
      const context = canvas?.getContext("2d");
      const width = frame.displayWidth || frame.codedWidth || 1280;
      const height = frame.displayHeight || frame.codedHeight || 720;
      if (canvas && context && !this._presentationBlocked) {
        if (canvas.width !== width) {
          canvas.width = width;
        }
        if (canvas.height !== height) {
          canvas.height = height;
        }
        context.drawImage(frame, 0, 0, canvas.width, canvas.height);
        const status = this.shadowRoot?.querySelector("[data-wall-video-status]");
        if (status) status.hidden = true;
      }
      this._stats.frames += 1;
      this._stats.codedSize = `${frame.codedWidth || "n/a"}x${frame.codedHeight || "n/a"}`;
      const rect = frame.visibleRect;
      this._stats.visibleSize = rect
        ? `${rect.width || "n/a"}x${rect.height || "n/a"}`
        : "n/a";
      this._stats.displaySize = `${frame.displayWidth || "n/a"}x${frame.displayHeight || "n/a"}`;
      const receiveAt = this._pendingReceives.shift();
      if (receiveAt !== undefined) {
        this._stats.receiveToDrawMs.push(now - receiveAt);
      }
      const decodeStartedAt = this._pendingDecodeStarts.shift();
      if (decodeStartedAt !== undefined) {
        this._stats.decodeMs.push(now - decodeStartedAt);
      }
      frame.close();
      this._setStatus("кадры декодируются");
      this._refreshCounters();
    }

    _stop(reason, emit) {
      this._stopAudio();
      if (this._activityTimer !== null) {
        clearInterval(this._activityTimer);
        this._activityTimer = null;
      }
      this._finishAppExit?.(false);
      if (!this._running) {
        return;
      }
      this._running = false;
      this._runGeneration += 1;
      this._stats.stopReason = reason;
      if (this.panelSurveillance) console.info(
        `COMELIT_PANEL_SURVEILLANCE=${safeEntityId(this._selected) || "n/a"},${this._stats.frames},${this._stats.gaps},${reason}`);
      if (this._timer) {
        clearTimeout(this._timer);
        this._timer = null;
      }
      const socket = this._socket;
      this._socket = null;
      if (socket && socket.readyState < WebSocket.CLOSING) {
        socket.close();
      }
      const decoder = this._decoder;
      this._decoder = null;
      if (decoder && decoder.state !== "closed") {
        decoder.close();
      }
      const entrance = this._selectedCamera()?.kind === "intercom_entrance";
      if (entrance) this._clearCanvas();
      this._setStatus("остановлено");
      if (emit) {
        this._emitFinal(reason);
      } else if (reason === "disconnect" && this._stats.audioScope) {
        console.log(this._audioReportLines().join("\n"));
      }
      this._syncControls();
      if (
        (entrance && reason !== "disconnect") ||
        (!entrance && emit && !["manual_stop", "duration_60s"].includes(reason))
      ) {
        this._notifyEmbeddedTerminal(this._hangupConfirmed ? "call_hangup"
          : this._hangupAttempted ? "call_hangup_unconfirmed" : reason);
      }
    }

    _audioReportLines() {
      const s = this._stats;
      return [
        `P139_AUDIO_SCOPE=${s.audioScope}`,
        `P139_AUDIO_BROWSER_RX_FRAMES=${s.audioWsRxFrames}`,
        `P139_AUDIO_PLAYBACK_COMPLETED_FRAMES=${s.audioPlaybackCompleted}`,
        `P139_AUDIO_MIC_WS_FRAMES=${s.audioMicWsFrames}`,
        ...(this.wallPanel ? [
          `P139_PANEL_AUDIO_CONTEXT=${s.panelAudioContext}`,
          `P139_PANEL_MIC_CAPTURE=${s.panelMicSampleRate},${s.panelMicCallbacks},${s.panelMicSamples},${s.panelMicBlockMax},${Math.round(s.panelMicMaxGapMs)}`,
          `P139_PANEL_MIC_QUEUE=${s.panelMicFramesMade},${s.panelMicDropped},${s.panelMicBackpressure},${s.panelMicQueueMax},${s.panelMicLateCallbacks}`,
          `P139_PANEL_MIC_RESET=${s.panelMicCleared},${s.panelMicPartialDiscarded},${s.panelMicCaptureResets},${Math.round(s.panelMicClockGapMaxMs)}`,
          `P139_PANEL_MIC_SETTINGS=${s.panelMicSettings}`,
          `P139_PANEL_MIC_WORKLET=${s.panelMicCaptureMode},${s.panelMicWorkletQuantum},${s.panelMicWorkletDropped},${s.panelMicWorkletBoundaryN},${Math.round(10000 * Math.sqrt(s.panelMicWorkletBoundarySq / Math.max(1, s.panelMicWorkletBoundaryN)))},${s.panelMicWorkletInteriorN},${Math.round(10000 * Math.sqrt(s.panelMicWorkletInteriorSq / Math.max(1, s.panelMicWorkletInteriorN)))}`,
          `P139_PANEL_MIC_SIGNAL=${s.panelMicLevelN},${Math.round(10000 * Math.sqrt(s.panelMicLevelSq / Math.max(1, s.panelMicLevelN)))},${Math.round(10000 * s.panelMicPeak)},${s.panelMicClipped},${s.panelMicQuiet},${s.panelMicPcmN},${Math.round(10000 * Math.sqrt(s.panelMicPcmSq / Math.max(1, s.panelMicPcmN)))},${Math.round(10000 * s.panelMicPcmPeak)}`,
          `P139_PANEL_MIC_BOUNDARY=${s.panelMicRawBoundaryN},${Math.round(10000 * Math.sqrt(s.panelMicRawBoundarySq / Math.max(1, s.panelMicRawBoundaryN)))},${s.panelMicRawInteriorN},${Math.round(10000 * Math.sqrt(s.panelMicRawInteriorSq / Math.max(1, s.panelMicRawInteriorN)))},${s.panelMicPcmBoundaryN},${Math.round(10000 * Math.sqrt(s.panelMicPcmBoundarySq / Math.max(1, s.panelMicPcmBoundaryN)))},${s.panelMicPcmInteriorN},${Math.round(10000 * Math.sqrt(s.panelMicPcmInteriorSq / Math.max(1, s.panelMicPcmInteriorN)))}`,
          `P139_PANEL_RX_QUEUE=${s.panelRxScheduled},${s.panelRxDropped},${s.panelRxQueueMax},${s.panelRxUnderruns}`,
          `P139_PANEL_RX_TIMING=${Math.round(s.panelRxMaxGapMs)},${s.panelRxLongGaps}`,
        ] : []),
      ];
    }

    _emitFinal(reason) {
      if (this._finalEmitted) {
        return;
      }
      this._finalEmitted = true;
      const s = this._stats;
      const duration = s.startedAt ? (performance.now() - s.startedAt) / 1000 : 0;
      const cleanStop = (
        reason === "manual_stop" ||
        reason === "duration_60s" ||
        reason === "duration_limit" ||
        reason === "source_eof"
      );
      const pass = (
        s.frames > 0 &&
        s.gaps === 0 &&
        !s.backlogStop &&
        !s.unsupported &&
        !s.error &&
        cleanStop
      );
      const intercomMediaToSourceOpenMs =
        s.intercomMediaReadyAt !== null && s.sourceOpenAt !== null
          ? s.sourceOpenAt - s.intercomMediaReadyAt
          : null;
      const sourceStartupMs =
        s.sourceOpenAt !== null && s.firstSourcePacketAt !== null
          ? s.firstSourcePacketAt - s.sourceOpenAt
          : null;
      const sourcePacketToBinaryMs =
        s.firstSourcePacketAt !== null && s.firstBinaryAt !== null
          ? s.firstBinaryAt - s.firstSourcePacketAt
          : null;
      const binaryToDecodeMs =
        s.firstBinaryAt !== null && s.firstDecodedAt !== null
          ? s.firstDecodedAt - s.firstBinaryAt
          : null;
      const block = [
        "=== COMELIT MINIAPP WEBCODECS LIVE CANARY ===",
        `RESULT=${pass ? "PASS" : "FAIL"}`,
        `FUNCTIONAL_PASS=${pass ? "true" : "false"}`,
        "TRANSPORT_BACKLOG_OBSERVED=unknown",
        `ENTITY_ID=${safeEntityId(this._selected) || "n/a"}`,
        `DURATION_S=${fmt(duration)}`,
        `CODEC=${s.codec}`,
        `ZERO_TRANSCODE=${s.zeroTranscode === null ? "n/a" : s.zeroTranscode ? "true" : "false"}`,
        `SOURCE_KIND=${s.sourceKind}`,
        ...(s.audioScope ? this._audioReportLines() : []),
        "",
        `WS_CONNECT_MS=${s.wsOpenAt ? fmt(s.wsOpenAt - s.startedAt) : "n/a"}`,
        `INTERCOM_MEDIA_READY_MS=${s.intercomMediaReadyAt !== null ? fmt(s.intercomMediaReadyAt - s.startedAt) : "n/a"}`,
        `INTERCOM_MEDIA_READY_SERVER_MS=${fmt(s.intercomMediaReadyServerMs)}`,
        `INTERCOM_MEDIA_TO_SOURCE_OPEN_MS=${fmt(intercomMediaToSourceOpenMs)}`,
        `SOURCE_OPEN_MS=${s.sourceOpenAt !== null ? fmt(s.sourceOpenAt - s.startedAt) : "n/a"}`,
        `FIRST_SOURCE_PACKET_MS=${s.firstSourcePacketAt !== null ? fmt(s.firstSourcePacketAt - s.startedAt) : "n/a"}`,
        `FIRST_BINARY_MS=${s.firstBinaryAt ? fmt(s.firstBinaryAt - s.startedAt) : "n/a"}`,
        `FIRST_DECODED_FRAME_MS=${s.firstDecodedAt ? fmt(s.firstDecodedAt - s.startedAt) : "n/a"}`,
        `SOURCE_OPEN_SERVER_MS=${fmt(s.sourceOpenServerMs)}`,
        `FIRST_SOURCE_PACKET_SERVER_MS=${fmt(s.firstSourcePacketServerMs)}`,
        `SOURCE_STARTUP_MS=${fmt(sourceStartupMs)}`,
        `SOURCE_PACKET_TO_BINARY_MS=${fmt(sourcePacketToBinaryMs)}`,
        `BINARY_TO_DECODE_MS=${fmt(binaryToDecodeMs)}`,
        "",
        `UNITS_RECEIVED=${s.units}`,
        `FRAMES_DECODED=${s.frames}`,
        `KEYFRAMES_RECEIVED=${s.keyframes}`,
        `SEQUENCE_GAPS=${s.gaps}`,
        "",
        `DECODE_P50_MS=${percentile(s.decodeMs, 0.50)}`,
        `DECODE_P95_MS=${percentile(s.decodeMs, 0.95)}`,
        `DECODE_MAX_MS=${maxValue(s.decodeMs)}`,
        "",
        `INTERARRIVAL_P50_MS=${percentile(s.interarrivalMs, 0.50)}`,
        `INTERARRIVAL_P95_MS=${percentile(s.interarrivalMs, 0.95)}`,
        `INTERARRIVAL_MAX_MS=${maxValue(s.interarrivalMs)}`,
        "",
        `MAX_DECODE_QUEUE=${s.maxDecodeQueue}`,
        `SOURCE_PTS_DRIFT_MS=${s.sourcePtsDriftMs.length ? fmt(s.sourcePtsDriftMs[s.sourcePtsDriftMs.length - 1]) : "n/a"}`,
        `SOURCE_PTS_DRIFT_P95_MS=${percentile(s.sourcePtsDriftMs, 0.95)}`,
        `SOURCE_PTS_DRIFT_MAX_MS=${maxValue(s.sourcePtsDriftMs)}`,
        `SERVER_QUEUE_DRIFT_MS=${s.serverQueueDriftMs.length ? fmt(s.serverQueueDriftMs[s.serverQueueDriftMs.length - 1]) : "n/a"}`,
        `SERVER_QUEUE_DRIFT_P95_MS=${percentile(s.serverQueueDriftMs, 0.95)}`,
        `SERVER_QUEUE_DRIFT_MAX_MS=${maxValue(s.serverQueueDriftMs)}`,
        `TRANSPORT_DRIFT_MS=${s.transportDriftMs.length ? fmt(s.transportDriftMs[s.transportDriftMs.length - 1]) : "n/a"}`,
        `TRANSPORT_DRIFT_P95_MS=${percentile(s.transportDriftMs, 0.95)}`,
        `TRANSPORT_DRIFT_MAX_MS=${maxValue(s.transportDriftMs)}`,
        "",
        `CODED_SIZE=${s.codedSize}`,
        `VISIBLE_SIZE=${s.visibleSize}`,
        `DISPLAY_SIZE=${s.displaySize}`,
        "",
        `RECEIVE_TO_DRAW_P50_MS=${percentile(s.receiveToDrawMs, 0.50)}`,
        `RECEIVE_TO_DRAW_P95_MS=${percentile(s.receiveToDrawMs, 0.95)}`,
        `STOP_REASON=${reason}`,
        `BACKLOG_STOP=${s.backlogStop ? "true" : "false"}`,
        `DROPPED_UNITS=0`,
        "",
        `COMELIT_ENTRANCE_OPEN=${s.comelitEntranceOpen ? "true" : "false"}`,
        `COMELIT_MEDIA_STARTED=${s.comelitMediaStarted ? "true" : "false"}`,
        "DOOR_ACTIONS=0",
        "GATE_ACTIONS=0",
      ].join("\n");
      s.finalBlock = block;
      console.log(block);
      const pre = this.shadowRoot?.querySelector("[data-result]");
      if (pre) {
        pre.textContent = block;
      }
    }
  }

  if (!customElements.get(TAG)) {
    customElements.define(TAG, MiniAppWebCodecsViewer);
  }
})();
