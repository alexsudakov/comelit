const CARD_TAG = "comelit-card";

const INTERCOM_UNIQUE_IDS = Object.freeze({
  entranceCamera: "comelit_entrance_camera",
  entranceMedia: "comelit_entrance_media_session",
  entranceDoor: "comelit_main_entrance_open_door",
  gateDoor: "comelit_main_gate_open_door",
  listenerStatus: "comelit_listener_status",
  callState: "comelit_call_state",
});

const CALL_STATE_LABELS = Object.freeze({
  idle: "Нет активного вызова",
  ringing: "Входящий вызов",
  answering: "Ответ",
  in_call: "Разговор",
  ending: "Завершение",
  error: "Ошибка вызова",
});

const ACTIVE_CALL_STATES = new Set([
  "ringing",
  "answering",
  "in_call",
  "ending",
]);

const INTERCOM_CAMERA_UNIQUE_IDS = new Set([
  INTERCOM_UNIQUE_IDS.entranceCamera,
  "comelit_gate_camera",
]);

function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#039;");
}

function domainOf(entityId) {
  return String(entityId || "").split(".", 1)[0];
}

class ComelitCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._config = {};
    this._hass = undefined;
    this._entityRegistry = [];
    this._labelRegistry = [];
    this._registryPromise = undefined;
    this._registryLoaded = false;
    this._registryError = undefined;
    this._activeTab = "intercom";
    this._selectedCamera = undefined;
    this._viewerGeneration = 0;
    this._viewerElement = undefined;
    this._surveillanceViewerMode = "webcodecs";
    this._surveillanceViewerFallbackReason = undefined;
    this._webcodecsViewerElement = undefined;
    this._intercomViewerGeneration = 0;
    this._intercomViewerElement = undefined;
    this._entranceIntent = undefined;
    this._entranceParkUntil = 0;
    this._entranceResumeGeneration = 0;
    this._entranceBlocked = false;
    this._entranceResuming = false;
    this._entranceChecking = false;
    this._entranceNeedsRefresh = false;
    this._onEntranceVisibility = () => {
      if (document.hidden) {
        this._pauseEntrance();
        this._stopPanelSurveillance("Просмотр приостановлен. Выберите камеру.");
      } else this._resumeEntrance();
    };
    this._onEntrancePageHide = () => {
      this._pauseEntrance();
      this._stopPanelSurveillance("Просмотр приостановлен. Выберите камеру.");
    };
    this._onEntrancePageShow = () => this._resumeEntrance();
    this._onWallBlur = () => {
      if (this._hass?.comelitHostNativeForeground?.() === true) return;
      this._stopPanelSurveillance("Просмотр приостановлен. Выберите камеру.");
      if (this._wallLayout && ((this._entranceIntent && !this._entranceIntent.eventId) ||
          this._entranceChecking)) this._pauseEntrance();
    };
    this._selectedIntercomPanel = "entrance";
    this._doorActionInFlight = new Set();
    this._doorActionMessage = undefined;
    this._rendered = false;
    this._focusedCallEventId = undefined;
    this._forceFullRender = false;
    this._wallLayout = false;
    this._wallOpenedEvent = null;
    this._wallPreviewEpochUsed = null;
    this._wallPreviewTabRequested = false;
    this._wallPreviewAttempted = false;
    this._wallSurveillanceArmed = false;
    this._wallRejoin = null;
    this._wallRejoinBudget = null;
  }

  static getStubConfig() {
    return {
      default_tab: "intercom",
      surveillance: {
        include: [],
        exclude: [],
      },
    };
  }

  connectedCallback() {
    document.addEventListener("visibilitychange", this._onEntranceVisibility);
    window.addEventListener("pagehide", this._onEntrancePageHide);
    window.addEventListener("pageshow", this._onEntrancePageShow);
    window.addEventListener("blur", this._onWallBlur);
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._onEntranceVisibility);
    window.removeEventListener("pagehide", this._onEntrancePageHide);
    window.removeEventListener("pageshow", this._onEntrancePageShow);
    window.removeEventListener("blur", this._onWallBlur);
    this._stopPanelSurveillance();
    this.endEntranceViewing();
    this._entranceParkUntil = 0;
  }

  get _intercomViewerOpen() {
    return Boolean(this._entranceIntent);
  }

  setConfig(config) {
    if (!config || typeof config !== "object") {
      throw new Error("Comelit card configuration is required");
    }

    const defaultTab =
      config.default_tab === "surveillance" || config.default_tab === "webcodecs"
        ? config.default_tab
        : "intercom";
    const webcodecsEnabled = config.webcodecs?.enabled === true;
    const webcodecsSurveillancePrimary =
      config.webcodecs?.surveillance_primary === true;

    this._config = {
      ...config,
      webcodecs: {
        ...(config.webcodecs || {}),
        enabled: webcodecsEnabled,
        surveillance_primary: webcodecsSurveillancePrimary,
      },
      surveillance: {
        ...(config.surveillance || {}),
        include: Array.isArray(config.surveillance?.include)
          ? config.surveillance.include
          : [],
        exclude: Array.isArray(config.surveillance?.exclude)
          ? config.surveillance.exclude
          : [],
      },
    };

    this._activeTab =
      defaultTab === "webcodecs" && !webcodecsEnabled ? "intercom" : defaultTab;
    this._selectedCamera = undefined;
    this._surveillanceViewerMode = "webcodecs";
    this._surveillanceViewerFallbackReason = undefined;
    this.endEntranceViewing();
    this._entranceParkUntil = 0;
    this._forceFullRender = true;
    this._render();
  }

  set hass(hass) {
    const firstHass = !this._hass;
    this._hass = hass;
    this._loadRegistries();

    if (firstHass || !this._rendered) {
      this._maybeFocusIncomingCall();
      this._render();
      return;
    }

    if (this._maybeFocusIncomingCall() || this._wallLayout !== this._wallCallActive()) {
      if (this._wallLayout !== this._wallCallActive()) this._forceFullRender = true;
      this._render();
      return;
    }

    this._updateDynamicState();
  }

  getCardSize() {
    return 8;
  }

  getGridOptions() {
    return {
      columns: 12,
      min_columns: 6,
    };
  }

  async _loadRegistries() {
    if (!this._hass || this._registryLoaded || this._registryPromise) {
      return this._registryPromise;
    }

    this._registryPromise = Promise.all([
      this._hass.callWS({ type: "config/entity_registry/list" }),
      this._hass.callWS({ type: "config/label_registry/list" }),
    ])
      .then(([entities, labels]) => {
        this._entityRegistry = Array.isArray(entities) ? entities : [];
        this._labelRegistry = Array.isArray(labels) ? labels : [];
        this._registryLoaded = true;
        this._registryError = undefined;
      })
      .catch((error) => {
        this._registryError =
          error instanceof Error ? error.message : "registry_unavailable";
      })
      .finally(() => {
        this._registryPromise = undefined;
        this._maybeFocusIncomingCall();
        this._render();
      });

    return this._registryPromise;
  }

  _resolveLabelId() {
    const requested = this._config.surveillance?.label;
    if (!requested) {
      return undefined;
    }

    const direct = this._labelRegistry.find(
      (entry) => entry.label_id === requested,
    );
    if (direct) {
      return direct.label_id;
    }

    const normalized = String(requested).trim().toLocaleLowerCase();
    const byName = this._labelRegistry.find(
      (entry) =>
        String(entry.name || "")
          .trim()
          .toLocaleLowerCase() === normalized,
    );
    return byName?.label_id || String(requested);
  }

  _entryForEntity(entityId) {
    return this._entityRegistry.find((entry) => entry.entity_id === entityId);
  }

  _resolveByUniqueId(uniqueId) {
    return this._entityRegistry.find(
      (entry) => entry.platform === "comelit" && entry.unique_id === uniqueId,
    );
  }

  _isIntercomCameraEntry(entry) {
    return (
      entry?.platform === "comelit" &&
      INTERCOM_CAMERA_UNIQUE_IDS.has(entry.unique_id)
    );
  }

  _surveillanceEntities() {
    // Resolve registry identity before an explicit include can create a player.
    if (!this._registryLoaded) return [];
    const surveillance = this._config.surveillance || {};
    const labelId = this._resolveLabelId();
    const include = surveillance.include || [];
    const exclude = new Set(surveillance.exclude || []);
    const ids = new Set();

    if (labelId) {
      for (const entry of this._entityRegistry) {
        if (
          domainOf(entry.entity_id) === "camera" &&
          Array.isArray(entry.labels) &&
          entry.labels.includes(labelId)
        ) {
          ids.add(entry.entity_id);
        }
      }
    }

    for (const entityId of include) {
      if (domainOf(entityId) === "camera") {
        ids.add(entityId);
      }
    }

    const result = [];
    for (const entityId of ids) {
      if (exclude.has(entityId)) {
        continue;
      }

      const entry = this._entryForEntity(entityId);
      if (this._isIntercomCameraEntry(entry)) {
        continue;
      }

      const state = this._hass?.states?.[entityId];
      const name =
        state?.attributes?.friendly_name ||
        entry?.name ||
        entry?.original_name ||
        entityId;

      result.push({
        entityId,
        name,
        state: state?.state || "unavailable",
        available: Boolean(state) && state.state !== "unavailable",
      });
    }

    result.sort((left, right) =>
      String(left.name).localeCompare(String(right.name), undefined, {
        sensitivity: "base",
      }),
    );

    return result;
  }

  _webcodecsEntities() {
    return this._surveillanceEntities();
  }

  _webcodecsEnabled() {
    return this._config.webcodecs?.enabled === true;
  }

  _webcodecsSurveillancePrimary() {
    return this._config.webcodecs?.surveillance_primary === true;
  }

  _intercomModel() {
    const resolve = (key) => {
      const entry = this._resolveByUniqueId(INTERCOM_UNIQUE_IDS[key]);
      const state = entry ? this._hass?.states?.[entry.entity_id] : undefined;
      return {
        entry,
        state,
      };
    };

    return {
      entranceCamera: resolve("entranceCamera"),
      entranceMedia: resolve("entranceMedia"),
      entranceDoor: resolve("entranceDoor"),
      gateDoor: resolve("gateDoor"),
      listenerStatus: resolve("listenerStatus"),
      callState: resolve("callState"),
    };
  }

  _callPresentation() {
    const model = this._intercomModel();
    const state = model.callState.state;
    const callState = state?.state || "unavailable";
    const panel = state?.attributes?.panel || null;
    const eventId = state?.attributes?.event_id || null;
    const active = ACTIVE_CALL_STATES.has(callState);
    const error = callState === "error" ? state?.attributes?.last_error : null;
    const label = error === "answer_unconfirmed" ? "Ответ на вызов не подтверждён"
      : error === "hangup_unconfirmed" ? "Завершение вызова не подтверждено"
      : CALL_STATE_LABELS[callState] || callState;

    return {
      state: callState,
      label,
      panel,
      eventId,
      active,
      mediaAttached: state?.attributes?.media_attached === true,
    };
  }

  _panelLockedByCall(panel, call) {
    const gateDuringEntranceCall =
      panel === "gate" &&
      call.active &&
      call.panel === "entrance";
    return (
      call.active &&
      Boolean(call.panel) &&
      call.panel !== panel &&
      !gateDuringEntranceCall
    );
  }

  _maybeFocusIncomingCall() {
    if (!this._registryLoaded || !this._hass) {
      return false;
    }

    const call = this._callPresentation();
    const panelOtherCall = this._hass?.comelitCompactUI &&
      this._activeTab === "surveillance" && ["answering", "in_call"].includes(call.state);
    if (
      (call.state !== "ringing" && !panelOtherCall) ||
      !call.eventId ||
      (call.eventId === this._focusedCallEventId && !panelOtherCall)
    ) {
      return false;
    }

    this._stopPanelSurveillance();
    this._focusedCallEventId = call.eventId;
    this._wallPreviewEpochUsed = this._hass?.comelitPreviewEpoch;
    this._wallPreviewTabRequested = false;
    this._wallPreviewAttempted = false;
    this._activeTab = "intercom";
    // A new authoritative Ring ends the previous viewing intent, even on
    // the same panel. Do not mount HLS or another viewer automatically.
    this.endEntranceViewing();
    this._entranceParkUntil = 0;
    this._forceFullRender = true;
    if (call.panel === "entrance" || call.panel === "gate") {
      this._selectedIntercomPanel = call.panel;
    }
    return true;
  }

  _canPreserveIntercomWebCodecsViewer() {
    const viewer = this._intercomViewerElement;
    const target = this.shadowRoot?.querySelector("#intercom-viewer");
    return (
      this._rendered &&
      // During park the viewer stays connected after its intent is cleared.
      (!this._entranceIntent || this._activeTab === "intercom") &&
      this._selectedIntercomPanel === "entrance" &&
      viewer?.tagName?.toLowerCase() === "miniapp-webcodecs-viewer" &&
      viewer.isConnected &&
      target?.contains(viewer)
    );
  }

  _canPreserveSurveillanceWebCodecsViewer() {
    const viewer = this._viewerElement;
    const target = this.shadowRoot?.querySelector("#viewer");
    return (
      this._rendered &&
      this._activeTab === "surveillance" &&
      Boolean(this._selectedCamera) &&
      this._surveillanceViewerMode === "webcodecs" &&
      this._webcodecsSurveillancePrimary() &&
      viewer?.tagName?.toLowerCase() === "miniapp-webcodecs-viewer" &&
      viewer.isConnected &&
      target?.contains(viewer)
    );
  }

  _render() {
    if (!this.shadowRoot) {
      return;
    }

    const forceFullRender = this._forceFullRender;
    this._forceFullRender = false;
    if (
      !forceFullRender &&
      (
        this._canPreserveIntercomWebCodecsViewer() ||
        this._canPreserveSurveillanceWebCodecsViewer()
      )
    ) {
      // Home Assistant state refreshes and semantically unchanged card renders
      // must not destroy a healthy WSS session. Dynamic text/buttons can be
      // refreshed in place without replacing the embedded viewer node.
      this._updateDynamicState();
      return;
    }

    const nextWall = this._wallCallActive();
    if (this._wallLayout && !nextWall) this.endEntranceViewing();
    this._wallLayout = nextWall;
    const wallSurveillance = this._wallSurveillanceActive();
    this._hass?.comelitCompactLayout?.(nextWall || wallSurveillance);
    this._viewerGeneration += 1;
    this._viewerElement = undefined;
    this._webcodecsViewerElement = undefined;
    const cameras = this._hass ? this._surveillanceEntities() : [];
    if (
      this._selectedCamera &&
      !cameras.some((camera) => camera.entityId === this._selectedCamera)
    ) {
      this._selectedCamera = undefined;
    }
    if (!this._selectedCamera && cameras.length > 0) {
      this._selectedCamera = (this._hass?.comelitCompactUI
        ? cameras.find(camera => camera.available) || cameras[0] : cameras[0]).entityId;
    }

    const intercomContent = this._wallLayout ? this._renderWallCall() : this._renderIntercom();
    const surveillanceContent = wallSurveillance
      ? this._renderWallSurveillance(cameras) : this._renderSurveillance(cameras);
    const webcodecsEnabled = this._webcodecsEnabled();
    const webcodecsContent = webcodecsEnabled
      ? this._renderWebCodecs()
      : "";

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          --comelit-gap: 12px;
          container-type: inline-size;
        }

        ha-card {
          overflow: hidden;
          padding: 0;
        }

        .tabs {
          display: grid;
          grid-template-columns: repeat(${webcodecsEnabled ? 3 : 2}, 1fr);
          gap: 4px;
          padding: 8px;
          border-bottom: 1px solid var(--divider-color);
        }

        .tab {
          border: 0;
          border-radius: 10px;
          padding: 10px 12px;
          background: transparent;
          color: var(--primary-text-color);
          font: inherit;
          cursor: pointer;
          overflow-wrap: anywhere;
        }

        .tab.active {
          background: var(--secondary-background-color);
          color: var(--primary-color);
          font-weight: 600;
        }

        .content {
          padding: 12px;
        }

        .tab-content[hidden] {
          display: none;
        }

        .notice {
          padding: 18px;
          border-radius: 12px;
          background: var(--secondary-background-color);
          color: var(--secondary-text-color);
        }

        .error {
          color: var(--error-color);
        }

        .camera-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
          gap: 8px;
          margin-bottom: 12px;
        }

        .camera-choice {
          display: flex;
          align-items: center;
          gap: 8px;
          min-height: 48px;
          padding: 8px 10px;
          border: 1px solid var(--divider-color);
          border-radius: 12px;
          background: var(--card-background-color);
          color: var(--primary-text-color);
          font: inherit;
          text-align: left;
          cursor: pointer;
        }

        .camera-choice.selected {
          border-color: var(--primary-color);
          box-shadow: inset 0 0 0 1px var(--primary-color);
        }

        .status-dot {
          width: 9px;
          height: 9px;
          flex: 0 0 9px;
          border-radius: 50%;
          background: var(--success-color, #43a047);
        }

        .status-dot.unavailable {
          background: var(--disabled-text-color);
        }

        .camera-name {
          overflow: hidden;
          text-overflow: ellipsis;
          white-space: nowrap;
        }

        #viewer {
          min-height: 120px;
        }

        .intercom-grid {
          display: grid;
          grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
          gap: var(--comelit-gap);
          grid-area: doors;
        }

        .intercom-panel {
          padding: 14px;
          border: 1px solid var(--divider-color);
          border-radius: 14px;
          background: var(--card-background-color);
          transition: opacity 120ms ease, border-color 120ms ease;
        }

        .intercom-panel.active-call {
          border-color: var(--primary-color);
          box-shadow: inset 0 0 0 1px var(--primary-color);
        }

        .intercom-panel.call-locked {
          background: var(--secondary-background-color);
        }

        .call-banner {
          grid-area: status;
          display: flex;
          justify-content: space-between;
          gap: 12px;
          align-items: center;
          margin-bottom: 12px;
          padding: 10px 12px;
          border-radius: 12px;
          background: var(--secondary-background-color);
        }

        .call-banner.active {
          border: 1px solid var(--primary-color);
        }

        .call-panel-name {
          color: var(--secondary-text-color);
          font-size: 0.9rem;
        }

        .intercom-panel.selected-panel {
          border-color: var(--primary-color);
        }

        .panel-select {
          display: flex;
          width: 100%;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          border: 0;
          padding: 0;
          background: transparent;
          color: var(--primary-text-color);
          font: inherit;
          font-size: 1rem;
          font-weight: 600;
          text-align: left;
          cursor: pointer;
        }

        .panel-select:disabled {
          cursor: default;
        }

        .panel-status {
          min-width: 0;
          overflow-wrap: anywhere;
          color: var(--secondary-text-color);
          font-size: 0.82rem;
          font-weight: 400;
          text-align: right;
        }

        .door-action,
        .secondary-action {
          border: 0;
          border-radius: 10px;
          padding: 10px 14px;
          font: inherit;
          cursor: pointer;
        }

        .door-action {
          width: 100%;
          margin-top: 14px;
          background: var(--primary-color);
          color: var(--text-primary-color, white);
          font-weight: 600;
        }

        .secondary-action {
          background: var(--secondary-background-color);
          color: var(--primary-text-color);
        }

        .door-action:disabled,
        .secondary-action:disabled {
          opacity: 0.45;
          cursor: default;
        }

        .intercom-viewer-block {
          grid-area: viewer;
          margin-top: 12px;
        }

        .viewer-toolbar {
          display: flex;
          align-items: center;
          justify-content: space-between;
          gap: 12px;
          margin-bottom: 8px;
        }

        #intercom-viewer {
          min-height: 120px;
        }

        .notice.compact {
          padding: 12px;
        }

        .action-message {
          grid-area: feedback;
          margin-top: 12px;
          padding: 12px;
          border-radius: 10px;
          background: var(--secondary-background-color);
          color: var(--secondary-text-color);
        }

        .action-message:empty {
          display: none;
        }

        .runtime-status {
          grid-area: runtime;
          margin-top: 12px;
        }

        .intercom-panel h3 {
          margin: 0 0 8px 0;
          font-size: 1rem;
        }

        .meta {
          margin-top: 6px;
          color: var(--secondary-text-color);
          font-size: 0.9rem;
        }
        .tab, .panel-select, .door-action, .secondary-action {
          min-height: 44px;
          min-width: 44px;
        }

        [data-tab-panel="intercom"]:not([hidden]) {
          display: grid;
          grid-template-areas: "status" "viewer" "doors" "feedback" "runtime";
          min-width: 0;
        }

        @container (min-width: 710px) {
          [data-tab-panel="intercom"]:not([hidden]) {
            grid-template-columns: minmax(0, 3fr) minmax(220px, 2fr);
            grid-template-areas: "status status" "viewer doors" "feedback feedback" "runtime runtime";
            column-gap: 12px;
            align-items: start;
          }
        }

        @media (max-height: 540px) {
          .tabs, .content { padding: 3px; }
          .call-banner { margin: 0 0 3px; padding: 3px 6px; gap: 4px; }
          .intercom-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 4px; }
          .intercom-panel { padding: 3px; }
          .door-action { margin-top: 0; padding: 3px; }
          .panel-select { gap: 4px; }
          .intercom-viewer-block, .runtime-status { margin-top: 0; }
          .viewer-toolbar { gap: 4px; margin-bottom: 3px; }
          #intercom-viewer { min-height: 0; }
          .action-message { margin-top: 3px; padding: 3px 6px; }

          @container (min-width: 440px) and (max-width: 709px) {
            [data-tab-panel="intercom"]:not([hidden]) {
              grid-template-columns: minmax(0, 2fr) minmax(0, 2fr) minmax(104px, 1fr);
              grid-template-areas: "status camera camera" "viewer viewer viewer" "doors doors doors"
                "feedback feedback runtime";
              gap: 3px 6px;
            }
            .intercom-viewer-block { display: contents; }
            .viewer-toolbar { grid-area: camera; margin: 0; }
            .intercom-feed {
              grid-area: viewer;
              min-width: 0;
              --comelit-intercom-video-columns: minmax(0, 2fr) minmax(0, 3fr);
            }
            .call-banner {
              flex-direction: column;
              align-items: flex-start;
              justify-content: center;
              margin: 0;
              gap: 0;
            }
            .intercom-panel {
              display: grid;
              grid-template-columns: repeat(2, minmax(0, 1fr));
              gap: 4px;
            }
            .panel-select {
              flex-direction: column;
              align-items: flex-start;
              justify-content: center;
            }
            .panel-status { text-align: left; }
            /* Feedback shares the compact status typography, rather than
               adding a full body-text block below the call controls. */
            .action-message { margin-top: 0; font-size: 0.9rem; line-height: 1.25; }
          }
        }
        ${this._wallLayout || wallSurveillance ? this._wallStyles() : ""}
      </style>
      <ha-card${this._wallLayout ? ' class="wall-call"' : wallSurveillance ? ' class="wall-call wall-surveillance"' : ""}>
        <div class="tabs">
          <button
            class="tab ${this._activeTab === "intercom" ? "active" : ""}"
            data-tab="intercom"
          >Домофон</button>
          <button
            class="tab ${this._activeTab === "surveillance" ? "active" : ""}"
            data-tab="surveillance"
          >Видеонаблюдение</button>
          ${webcodecsEnabled ? `
          <button
            class="tab ${this._activeTab === "webcodecs" ? "active" : ""}"
            data-tab="webcodecs"
          >WebCodecs</button>
          ` : ""}
        </div>
        <div
          class="content tab-content"
          data-tab-panel="intercom"
          ${this._activeTab === "intercom" ? "" : "hidden"}
        >
          ${intercomContent}
        </div>
        <div
          class="content tab-content"
          data-tab-panel="surveillance"
          ${this._activeTab === "surveillance" ? "" : "hidden"}
        >
          ${surveillanceContent}
        </div>
        ${webcodecsEnabled ? `
        <div
          class="content tab-content"
          data-tab-panel="webcodecs"
          ${this._activeTab === "webcodecs" ? "" : "hidden"}
        >
          ${webcodecsContent}
        </div>
        ` : ""}
      </ha-card>
    `;

    this._bindHandlers();
    this._rendered = true;

    if (
      this._selectedIntercomPanel === "entrance" &&
      this._entranceIntent &&
      !this._intercomViewerElement
    ) {
      this._mountIntercomViewer();
    }

    if (this._activeTab === "surveillance" && this._selectedCamera &&
        (!wallSurveillance || this._wallSurveillanceArmed)) {
      this._mountViewer(this._selectedCamera);
    }

    if (this._activeTab === "webcodecs" && webcodecsEnabled) {
      this._mountWebCodecsViewer(this._webcodecsEntities());
    }

    this._updateDynamicState();
  }

  _updateDynamicState() {
    if (!this._hass || !this.shadowRoot) {
      return;
    }

    if (this._wallSurveillanceActive()) {
      if (this._wallSurveillanceArmed && !this._wallSurveillanceCanOpen(this._selectedCamera)) {
        this._stopPanelSurveillance(this._hass.comelitStateFresh !== true
          ? "Связь с Home Assistant потеряна." : "Камера недоступна. Выберите камеру.");
      }
      this._updateWallSurveillanceControls();
    }
    if (this._viewerElement) {
      this._viewerElement.hass = this._hass;
    }
    if (this._entranceIntent && !this._entranceIntentMatches()) {
      this.endEntranceViewing(this._entranceIntent.eventId ? "Видео вызова завершено." : "Просмотр завершён.");
    } else if (this._intercomViewerElement) {
      this._intercomViewerElement.hass = this._hass;
    }
    if (this._webcodecsViewerElement) {
      this._webcodecsViewerElement.hass = this._hass;
      this._webcodecsViewerElement.cameras = this._webcodecsEntities();
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-camera]")) {
      const entityId = button.dataset.camera;
      const state = entityId ? this._hass.states?.[entityId] : undefined;
      const dot = button.querySelector(".status-dot");
      if (dot) {
        dot.classList.toggle(
          "unavailable",
          !state || state.state === "unavailable",
        );
      }
    }

    const model = this._intercomModel();
    const listener = this.shadowRoot.querySelector("[data-listener-state]");
    if (listener) {
      listener.textContent =
        model.listenerStatus.state?.state ||
        (model.listenerStatus.entry ? "unknown" : "entity unavailable");
    }

    const call = this._callPresentation();
    const callState = this.shadowRoot.querySelector("[data-call-state]");
    if (callState) {
      callState.textContent = call.label;
    }
    const callPanel = this.shadowRoot.querySelector("[data-call-panel]");
    if (callPanel) {
      callPanel.textContent = call.panel
        ? call.panel === "entrance"
          ? "Подъезд"
          : "Калитка"
        : this._wallLayout ? "Подъезд" : "";
    }
    const callMedia = this.shadowRoot.querySelector("[data-call-media]");
    if (callMedia) {
      callMedia.textContent = call.mediaAttached ? "видео активно" : "";
    }

    for (const panel of this.shadowRoot.querySelectorAll("[data-intercom-panel]")) {
      const panelId = panel.dataset.intercomPanel;
      panel.classList.toggle(
        "active-call",
        call.active && call.panel === panelId,
      );
      panel.classList.toggle(
        "call-locked",
        this._panelLockedByCall(panelId, call),
      );
      panel.querySelector("[data-intercom-select]").disabled =
        panel.classList.contains("call-locked");
    }

    this._updateDoorActionUi(model, call);
    if (this._wallLayout) {
      if (this._hass.comelitStateFresh !== true && this._entranceIntent) {
        this.endEntranceViewing("Связь с домофоном потеряна.");
      }
      this._maybeOpenWallCall();
      this._maybeOpenWallPreview();
      this._updateWallControls();
    }

    const cameraToggle = this.shadowRoot.querySelector(
      "[data-intercom-camera-toggle]",
    );
    if (cameraToggle) {
      const camera = this._cameraPresentation(model);
      const channelLabel = this._intercomChannelBusyLabel(model);
      cameraToggle.disabled = !camera.available || channelLabel !== null;
      cameraToggle.textContent =
        !camera.available ? "Камера недоступна"
          : channelLabel ?? (this._intercomViewerOpen ? "Скрыть камеру" : "Показать камеру");
    }
  }

  _doorPresentation(panel, model, call) {
    const item = panel === "entrance" ? model.entranceDoor : model.gateDoor;
    const state = item.state;
    const lockedByCall = this._panelLockedByCall(panel, call);
    const inFlight = this._doorActionInFlight.has(panel);
    const pressAllowed =
      Boolean(state) &&
      state.state !== "unavailable" &&
      state.attributes?.standard_press_allowed === true;
    const blockedByMedia = state?.attributes?.blocked_by_media_session === true;

    let status = "Недоступно";
    if (inFlight) {
      status = "Отправка…";
    } else if (lockedByCall) {
      status = "Недоступно во время другого вызова";
    } else if (blockedByMedia) {
      status = "Недоступно во время отдельной media-сессии";
    } else if (pressAllowed) {
      status = "Доступно";
    }

    return {
      item,
      pressAllowed,
      lockedByCall,
      inFlight,
      disabled: !pressAllowed || lockedByCall || inFlight,
      status,
    };
  }

  _cameraPresentation(model) {
    const state = model.entranceCamera.state;
    const attributes = state?.attributes || {};
    const rawPhase = attributes.media_phase;
    // No coercion: only a real string is a phase.  Anything else (absent, an
    // array, a number, an object) is unknown state, never "inactive".
    const phase = typeof rawPhase === "string" ? rawPhase : "";
    // The media manager is the only authority on whether the upstream channel
    // is still owned.  Fail closed: a free channel is *explicitly* confirmed by
    // its own "inactive" phase together with `media_active === false`.  A
    // viewer EOS is not a release, "error" is not a release, and an absent or
    // malformed attribute is unknown -- never free.
    const confirmedIdle =
      rawPhase === "inactive" && attributes.media_active === false;
    let channelState = "unknown";
    if (phase === "error") {
      channelState = "error";
    } else if (confirmedIdle) {
      // The on-demand manager being idle is not sufficient during a call.
      // Only a positively reported live attached source permits a join.
      // The backend still rechecks native ownership when OPEN is requested.
      const call = model.callState?.state;
      const callAttrs = call?.attributes || {};
      const listener = model.listenerStatus?.state;
      const previewReady =
        this._hass?.comelitStateFresh !== false &&
        listener?.state === "ready" &&
        listener.attributes?.preview_transport_ready === true;
      if (call?.state === "idle" && callAttrs.media_attached === false) {
        channelState = previewReady ? "idle" : "connecting";
      } else if (
        (["ringing", "answering", "in_call"].includes(call?.state) ||
          callAttrs.last_error === "answer_unconfirmed") &&
        callAttrs.panel === "entrance" &&
        typeof callAttrs.event_id === "string" &&
        callAttrs.event_id.length > 0
      ) {
        channelState = callAttrs.media_attached === true ? "attached" : "waiting";
      } else if (call?.state === "error") {
        // This is a local admission permit only. Keep the authoritative call
        // error and its identity visible; never synthesize idle or release.
        const recovered = attributes.media_recovery_admitted === true &&
          callAttrs.media_attached === false &&
          ["entrance", "gate"].includes(callAttrs.panel) &&
          typeof callAttrs.event_id === "string" && callAttrs.event_id.length > 0;
        channelState = recovered ? (previewReady ? "idle" : "connecting") : "error";
      }
    } else if (
      phase === "active" && attributes.media_active === true &&
      attributes.media_preview_joinable === true &&
      this._hass?.comelitStateFresh !== false &&
      model.callState?.state?.state === "idle" &&
      model.callState.state.attributes?.media_attached === false &&
      !model.callState.state.attributes?.event_id
    ) {
      channelState = "preview";
    } else if (
      ["starting", "active", "stopping"].includes(phase) ||
      attributes.media_active === true
    ) {
      channelState = "busy";
    }
    // Anything else -- no phase, an unrecognised phase, or "inactive" without
    // an explicit `media_active === false` -- stays "unknown" and is not
    // openable.
    return {
      entityId: model.entranceCamera.entry?.entity_id || null,
      available: Boolean(state) && state.state !== "unavailable",
      channelPhase: phase,
      channelState,
    };
  }

  _intercomChannelBusy(model) {
    const camera = this._cameraPresentation(model);
    return !this._intercomViewerOpen && (
      this._entranceChecking || this._entranceResuming ||
      Boolean(this._intercomViewerElement) ||
      !["idle", "preview", "attached"].includes(camera.channelState)
    );
  }

  _intercomChannelBusyLabel(model) {
    if (!this._intercomChannelBusy(model)) {
      return null;
    }
    const camera = this._cameraPresentation(model);
    if (this._entranceChecking || this._entranceResuming || camera.channelState === "connecting") {
      return "Подключение к домофону…";
    }
    if (camera.channelState === "error") {
      return "Камера недоступна";
    }
    if (camera.channelState === "unknown") {
      return "Состояние канала неизвестно";
    }
    if (camera.channelState === "waiting") {
      return "Видео вызова пока недоступно";
    }
    return "Освобождение канала…";
  }

  _renderSurveillance(cameras) {
    if (this._registryError) {
      return `
        <div class="notice error">
          Не удалось прочитать Home Assistant registry:
          ${escapeHtml(this._registryError)}
        </div>
      `;
    }

    if (!this._config.surveillance?.label &&
        (this._config.surveillance?.include || []).length === 0) {
      return `
        <div class="notice">
          Укажите surveillance.label или surveillance.include.
          Карточка намеренно не показывает все камеры Home Assistant автоматически.
        </div>
      `;
    }

    if (cameras.length === 0) {
      return `
        <div class="notice">
          В выбранном наборе пока нет камер.
        </div>
      `;
    }

    const choices = cameras
      .map(
        (camera) => `
          <button
            class="camera-choice ${camera.entityId === this._selectedCamera ? "selected" : ""}"
            data-camera="${escapeHtml(camera.entityId)}"
          >
            <span class="status-dot ${camera.available ? "" : "unavailable"}"></span>
            <span class="camera-name">${escapeHtml(camera.name)}</span>
          </button>
        `,
      )
      .join("");

    return `
      <div class="camera-grid">${choices}</div>
      <div id="viewer"></div>
    `;
  }

  _wallSurveillanceActive() {
    return Boolean(this._hass?.comelitCompactUI && this._registryLoaded &&
      this._activeTab === "surveillance");
  }

  _wallForeground() {
    return !document.hidden && this._hass?.comelitHostActive?.() !== false &&
      (this._hass?.comelitHostForeground?.() ?? document.hasFocus());
  }

  _wallSurveillanceCanOpen(entityId) {
    if (!this._wallSurveillanceActive() || !this.isConnected ||
        !this._wallForeground() || this._hass.comelitStateFresh !== true ||
        this._hass.comelitHostActive?.() === false) return false;
    const call = this._callPresentation();
    return call.state === "idle" && !call.eventId && !call.mediaAttached &&
      this._surveillanceEntities().some(camera => camera.entityId === entityId && camera.available);
  }

  _stopPanelSurveillance(message = "") {
    if (!this._hass?.comelitCompactUI || this._activeTab !== "surveillance") return;
    this._wallSurveillanceArmed = false;
    this._viewerGeneration += 1;
    const viewer = this._viewerElement;
    this._viewerElement = undefined;
    viewer?.close?.();
    const target = this.shadowRoot?.querySelector("#viewer");
    if (target) {
      target.replaceChildren();
      if (message) target.textContent = message;
    }
  }

  _renderWallSurveillance(cameras) {
    const current = cameras.find(camera => camera.entityId === this._selectedCamera);
    const choices = cameras.map(camera =>
      `<button type="button" data-camera="${escapeHtml(camera.entityId)}"
          aria-pressed="${camera.entityId === this._selectedCamera}" ${camera.available ? "" : "disabled"}>
        <span data-camera-name>${escapeHtml(camera.name.replaceAll("_", " "))}</span>
      </button>`).join("");
    return `<div class="wall-surveillance-screen">
      <header class="wall-header"><div><strong>Камеры</strong><span data-wall-camera-name>${escapeHtml(current?.name.replaceAll("_", " ") || "Видеонаблюдение")}</span></div>
        <div class="wall-header-actions"><button type="button" data-wall-intercom>Домофон</button><button type="button" data-wall-home aria-label="${this._hass?.comelitPanel ? "На главный экран" : "Закрыть окно"}" title="${this._hass?.comelitPanel ? "На главный экран" : "Закрыть окно"}">${this._wallIcon("home")}</button></div>
      </header>
      <div id="viewer">${cameras.length ? "Выберите камеру" : "Нет разрешённых камер видеонаблюдения"}</div>
      <div class="wall-camera-grid">${choices}</div>
    </div>`;
  }

  _updateWallSurveillanceControls() {
    const current = this._surveillanceEntities();
    const selected = current.find(camera => camera.entityId === this._selectedCamera);
    const label = this.shadowRoot?.querySelector("[data-wall-camera-name]");
    if (label) label.textContent = selected?.name.replaceAll("_", " ") || "Видеонаблюдение";
    for (const button of this.shadowRoot?.querySelectorAll(".wall-camera-grid [data-camera]") || []) {
      const camera = current.find(item => item.entityId === button.dataset.camera);
      button.disabled = !camera?.available || this._hass.comelitStateFresh !== true;
      button.setAttribute("aria-pressed", String(Boolean(selected && camera?.entityId === selected.entityId)));
    }
  }

  _renderWebCodecs() {
    if (!customElements.get("miniapp-webcodecs-viewer")) {
      return `
        <div class="notice">
          Экспериментальный WebCodecs модуль доступен только внутри Mini App.
        </div>
      `;
    }
    return '<miniapp-webcodecs-viewer></miniapp-webcodecs-viewer>';
  }

  _wallCallActive() {
    // The common Mini App entrance tab has one visual language whether
    // idle, viewing, ringing, or speaking. Surveillance keeps its own tab.
    // Preview admission is separately gated by a fresh authenticated host epoch.
    return Boolean(this._hass?.comelitCompactUI && this._registryLoaded && this._activeTab === "intercom");
  }

  _wallIcon(name) {
    const paths = {
      phone: "M5 4c1-1 3-.8 4 .3l2 3c.4.7.2 1.5-.4 2l-1.6 1.3c1.2 2.4 3 4.2 5.4 5.4l1.3-1.6c.5-.6 1.3-.8 2-.4l3 2c1.1 1 1.3 2.8.3 4-1.5 1.5-4 1.8-7 .5C8 18 5 15 3.5 9.5 3 7 3.6 5.4 5 4Z",
      end: "M3 15c2.4-3.1 5.4-4.5 9-4.5s6.6 1.4 9 4.5v3h-5v-2.6a11 11 0 0 0-8 0V18H3z",
      volume: "M3 9h4l5-4v14l-5-4H3zM16 8a6 6 0 0 1 0 8M19 5a10 10 0 0 1 0 14",
      volumeOff: "M3 9h4l5-4v14l-5-4H3zM16 9l5 6M21 9l-5 6",
      mic: "M9 10V5a3 3 0 0 1 6 0v5a3 3 0 0 1-6 0ZM5 11a7 7 0 0 0 14 0M12 18v4M9 22h6",
      micOff: "M9 8V5a3 3 0 0 1 6 0v8M5 11a7 7 0 0 0 12 5M12 18v4M9 22h6M3 3l18 18",
      bell: "M18 15v-5a6 6 0 0 0-12 0v5l-2 2h16zM10 20h4M3 3l18 18",
      lock: "M6 11h12v10H6zM9 11V7a3 3 0 0 1 6 0v4M12 15v3",
      gate: "M4 3v18M20 3v18M6 6h12v14H6zM10 6v14M14 6v14",
      camera: "M3 5h14v14H3zM17 10l4-3v10l-4-3",
      home: "M3 11l9-8 9 8M6 10v11h12V10M10 21v-7h4v7",
    };
    return `<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="${paths[name]}" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>`;
  }

  _wallStyles() {
    return `
      :host { --comelit-gap: 0px; color: #f0f5fb; }
      ha-card.wall-call { display: block; box-sizing: border-box; height: min(100vh, 560px); max-width: 760px;
        margin: 0 auto; padding: max(8px, env(safe-area-inset-top)) max(12px, env(safe-area-inset-right))
          max(12px, env(safe-area-inset-bottom)) max(12px, env(safe-area-inset-left));
        background: #192330; color: #f0f5fb; border: 0; border-radius: 0; }
      .wall-call { --wall-columns: minmax(0, 1fr) minmax(92px, 23%);
        --wall-rows: minmax(0, 1fr); --wall-controls-direction: column; }
      /* Orientation is presentation only: retain the existing DOM/viewer
         and use compatible media queries (including a square viewport). */
      @media (orientation: portrait) {
        ha-card.wall-call { height: 100vh; height: 100dvh; }
        .wall-call { --wall-columns: minmax(0, 1fr); --wall-rows: minmax(0, 1fr) auto;
          --wall-controls-direction: row; }
      }
      @media (aspect-ratio: 1/1) {
        ha-card.wall-call { height: min(100vh, 560px); }
        .wall-call { --wall-columns: minmax(0, 1fr) minmax(92px, 23%);
          --wall-rows: minmax(0, 1fr); --wall-controls-direction: column; }
      }
      .wall-call .tabs { display: none; }
      .wall-call [data-tab-panel="intercom"]:not([hidden]), .wall-surveillance [data-tab-panel="surveillance"]:not([hidden]) {
        display: block; width: 100%; padding: 0; height: 100%;
      }
      .wall-call [hidden] { display: none !important; }
      .wall-screen { height: 100%; display: grid; grid-template-rows: 52px minmax(0, 1fr); gap: 4px; }
      .wall-header { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
      .wall-header strong { display: block; font-size: 21px; line-height: 1.1; }
      .wall-header span { display: block; font-size: 15px; color: #b7c5d5; line-height: 1.3; }
      .wall-header-actions { display: flex; align-items: center; gap: 8px; flex: none; }
      .wall-call button[data-wall-cameras] { min-width: 76px; height: 48px; }
      .wall-grid { display: grid; grid-template-columns: var(--wall-columns); grid-template-rows: var(--wall-rows);
        gap: 12px; min-height: 0; }
      .wall-left { display: grid; grid-template-rows: minmax(0, 1fr) auto 96px; gap: 6px; min-width: 0; min-height: 0; }
      .wall-video { display: grid; min-height: 0; background: #080e16; border-radius: 16px; overflow: hidden; isolation: isolate; }
      .wall-video #intercom-viewer { grid-area: 1 / 1; min-height: 0; display: grid; align-items: center; justify-items: center;
        position: relative; z-index: 0;
        color: #b7c5d5; font-size: 15px; text-align: center; }
      .wall-video miniapp-webcodecs-viewer { width: 100%; height: 100%; min-height: 0; }
      .wall-retry { grid-area: 1 / 1; align-self: end; justify-self: center; margin: 6px; position: relative; z-index: 1; }
      .wall-access { display: grid; grid-template-columns: repeat(2, minmax(0,1fr)); gap: 10px; min-height: 0; }
      .wall-side { display: flex; flex-direction: var(--wall-controls-direction); min-height: 0; min-width: 0;
        gap: 8px; background: #263444; padding: 7px; border-radius: 18px; }
      .wall-side button { flex: 1 1 0; }
      .wall-call button { border: 0; border-radius: 14px; background: #354557; color: #f0f5fb; font-family: inherit; line-height: 1.15;
        font-size: 15px; font-weight: 600; min-width: 48px; min-height: 48px; padding: 6px; display: flex;
        flex-direction: column; align-items: center; justify-content: center; gap: 8px; cursor: pointer; text-align: center; }
      .wall-call button svg { width: 27px; height: 27px; flex: none; }
      .wall-call button [data-wall-label], .wall-call button small { min-width: 0; max-width: 100%; overflow-wrap: anywhere; }
      .wall-call button[data-wall-home] { width: 50px; height: 48px; flex: none; }
      .wall-call button[data-answer] { background: #116b47; }
      .wall-call button[data-hangup] { background: #b6323d; }
      .wall-call button[aria-pressed="true"] { background: #315345; color: #ddf8e9; }
      .wall-call button:disabled { opacity: .48; cursor: default; }
      .wall-call button small { font-size: 12px; line-height: 1.1; font-weight: 400; }
      .wall-call button small:empty { display: none; }
      .wall-surveillance-screen { display:grid; height:100%; min-height:0;
        grid-template-rows:52px minmax(0,1fr) auto; gap:8px; }
      .wall-surveillance .wall-header > div:first-child { min-width:0; }
      .wall-surveillance [data-wall-camera-name] { max-width:100%; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
      .wall-surveillance button[data-wall-intercom] { min-width:94px; height:48px; }
      .wall-surveillance #viewer { min-width:0; min-height:0; height:100%; width:100%;
        display:grid; place-items:center; background:#080e16; border-radius:16px; overflow:hidden;
        color:#b7c5d5; font-size:15px; text-align:center; }
      .wall-surveillance #viewer > miniapp-webcodecs-viewer,
      .wall-surveillance #viewer > miniapp-picture-entity { min-width:0; min-height:0; width:100%; height:100%; }
      .wall-surveillance #viewer .notice { margin:8px; background:transparent; color:#b7c5d5; }
      .wall-camera-grid { display:grid; grid-template-columns:repeat(3,minmax(0,1fr));
        grid-auto-rows:minmax(48px,auto); gap:6px; max-height:112px; overflow-y:auto; overscroll-behavior:contain; }
      .wall-surveillance .wall-camera-grid button { min-width:0; min-height:48px; width:100%; gap:4px;
        padding:4px 6px; font-size:14px; overflow-wrap:anywhere; }
      .wall-surveillance .wall-camera-grid button[aria-pressed="true"] { background:#31536d; color:#e4f2ff; outline:1px solid #65baf1; outline-offset:-1px; }
      .wall-surveillance .wall-camera-grid button:disabled { opacity:.5; }
      .wall-message { color: #b7c5d5; font-size: 13px; line-height: 1.15; min-height: 16px; overflow-wrap: anywhere; }
      .wall-message .error { color: #ffb8bf; }
      .wall-message [role="status"] { display: block; margin-top: 2px; }
      .wall-message [role="status"]:empty { display: none; }
      .wall-label { font-weight: 600; text-transform: uppercase; letter-spacing: .04em; }
      @media (max-height: 450px) { .wall-left { grid-template-rows: minmax(0,1fr) auto 80px; } .wall-call button { gap: 5px; font-size: 14px; } }
    `;
  }

  _renderWallCall() {
    const call = this._callPresentation();
    const button = (action, attr, icon, label) => `<button type="button" data-wall-action="${action}" ${attr} disabled>${this._wallIcon(icon)}<span data-wall-label>${label}</span></button>`;
    const door = (id, icon, label) => `<button type="button" data-door-action="${id}">${this._wallIcon(icon)}<span data-wall-label>${label}</span><small data-wall-door-status></small></button>`;
    return `<div class="wall-screen">
      <header class="wall-header"><div><strong data-call-panel>${call.panel === "gate" ? "Калитка" : "Подъезд"}</strong><span data-call-state>${escapeHtml(call.label)}</span></div>
      <div class="wall-header-actions"><button type="button" data-wall-cameras hidden>Камеры</button><button type="button" data-wall-home aria-label="${this._hass?.comelitPanel ? "На главный экран" : "Закрыть окно"}" title="${this._hass?.comelitPanel ? "На главный экран" : "Закрыть окно"}">${this._wallIcon("home")}</button></div></header>
      <div class="wall-grid"><div class="wall-left">
        <div class="wall-video"><div id="intercom-viewer">${call.panel === "gate" ? "Камера калитки недоступна" : "Подключение камеры…"}</div>
        <button type="button" class="wall-retry" data-wall-retry hidden>Повторить видео</button></div>
        <div class="wall-message"><span class="wall-label">Доступ</span> <span data-wall-status role="status"></span> <span data-door-action-message role="status"></span></div>
        <div class="wall-access">${door("entrance", "lock", "Открыть подъезд")}${door("gate", "gate", "Открыть калитку")}</div>
      </div><aside class="wall-side">
        ${button("answer", "data-answer", "phone", "Ответить")}
        ${button("listen", "data-listen hidden", "volumeOff", "Звук выкл.")}
        ${button("mic", "data-mic hidden", "micOff", "Микр. выкл.")}
        ${button("hangup", "data-hangup", "end", "Отклонить")}
        ${button("mute-ring", "data-wall-mute", "bell", "Откл. звонок")}
      </aside></div></div>`;
  }

  _openWallAttached() {
    const call = this._callPresentation();
    const model = this._intercomModel();
    const camera = this._cameraPresentation(model);
    if (!this._wallLayout || this._hass?.comelitStateFresh !== true || document.hidden ||
        this._hass?.comelitHostActive?.() === false || !this.isConnected || this._entranceIntent || this._intercomViewerElement ||
        !call.eventId || call.panel !== "entrance" || !call.mediaAttached ||
        (!["ringing", "answering", "in_call"].includes(call.state) && model.callState?.state?.attributes?.last_error !== "answer_unconfirmed") ||
        camera.channelState !== "attached" || !this._canOpenEntrance(model)) return false;
    this._cancelWallRejoin();
    this._wallOpenedEvent = call.eventId;
    this._entranceIntent = {entityId: camera.entityId, eventId: call.eventId,
      callState: call.state, callEventId: call.eventId, generation: ++this._intercomViewerGeneration};
    this._entranceParkUntil = 0;
    this._mountIntercomViewer();
    return true;
  }

  _cancelWallRejoin() {
    if (this._wallRejoin) clearTimeout(this._wallRejoin.timer);
    this._wallRejoin = null;
  }

  _wallRejoinCurrent(eventId) {
    const call = this._callPresentation();
    return this._wallLayout && this.isConnected && !document.hidden &&
      this._hass?.comelitStateFresh === true && this._hass?.comelitHostActive?.() !== false &&
      this._activeTab === "intercom" && this._selectedIntercomPanel === "entrance" &&
      ["ringing", "answering", "in_call"].includes(call.state) &&
      call.panel === "entrance" && call.eventId === eventId &&
      !this._entranceIntent && !this._intercomViewerElement;
  }

  _scheduleWallRejoin(eventId) {
    if (!eventId || !this._wallRejoinCurrent(eventId) || this._wallRejoin) return;
    if (this._wallRejoinBudget?.eventId !== eventId) this._wallRejoinBudget = {eventId, attempts: 0};
    const budget = this._wallRejoinBudget;
    // Previous attached owner cleanup can outlast six seconds.
    const waits = [1000, 2000, 4000, 8000];
    if (budget.attempts >= waits.length) return;
    const retry = {eventId, timer: null};
    this._wallRejoin = retry;
    retry.timer = setTimeout(() => {
      if (this._wallRejoin !== retry) return;
      this._wallRejoin = null;
      if (!this._wallRejoinCurrent(eventId)) return;
      // Fresh state must still positively admit the attached owner; a waiting
      // Ring never opens an idle preview. Count even a wait with no owner.
      if (!this._openWallAttached()) this._scheduleWallRejoin(eventId);
      this._updateWallControls();
    }, waits[budget.attempts++]);
  }

  _maybeOpenWallCall() {
    const call = this._callPresentation();
    if (this._wallRejoin && !this._wallRejoinCurrent(this._wallRejoin.eventId)) this._cancelWallRejoin();
    if (this._wallRejoinBudget?.eventId !== call.eventId) this._wallRejoinBudget = null;
    if (["ringing", "answering", "in_call"].includes(call.state) && call.eventId !== this._wallOpenedEvent && !this._entranceIntent &&
        !this._intercomViewerElement && this.isConnected) this._openWallAttached();
  }

  _wallIdlePreviewReady(model = this._intercomModel()) {
    const call = this._callPresentation();
    const camera = this._cameraPresentation(model);
    return this._wallLayout && this.isConnected &&
      this._hass?.comelitStateFresh === true && this._wallForeground() &&
      call.state === "idle" && !call.eventId && !call.mediaAttached &&
      ["idle", "preview"].includes(camera.channelState) && !this._entranceIntent &&
      !this._intercomViewerElement && this._canOpenEntrance(model);
  }

  _maybeOpenWallPreview() {
    const epoch = this._hass?.comelitPreviewEpoch;
    const pending = (Number.isInteger(epoch) && epoch !== this._wallPreviewEpochUsed) ||
      this._wallPreviewTabRequested;
    if (!pending || this._hass.comelitStateFresh !== true || document.hidden ||
        this._hass?.comelitHostActive?.() === false || !this.isConnected) return;
    const call = this._callPresentation();
    // Ring/active-call admission always wins. Never fall through to a
    // standalone preview when a call subsequently terminates to idle.
    if (call.state === "unavailable" || call.state === "unknown") return;
    if (call.state !== "idle" || call.eventId || call.mediaAttached) {
      this._wallPreviewEpochUsed = epoch;
      this._wallPreviewTabRequested = false;
      this._wallPreviewAttempted = false;
      return;
    }
    if (!this._wallIdlePreviewReady()) return;
    // Reserve before _toggleEntrance's synchronous update and fresh read.
    this._wallPreviewEpochUsed = epoch;
    this._wallPreviewTabRequested = false;
    this._wallPreviewAttempted = true;
    this._toggleEntrance();
  }

  _retryWallVideo() {
    if (this._intercomViewerElement?.wallControlState?.().videoRetry) {
      this._intercomViewerElement.retryVideo();
      return;
    }
    if (this._callPresentation().state === "idle") {
      if (this._entranceChecking || !this._wallIdlePreviewReady()) return;
      this._wallPreviewEpochUsed = this._hass?.comelitPreviewEpoch;
      this._hass?.comelitRetirePreview?.();
      this._wallPreviewTabRequested = false;
      this._wallPreviewAttempted = true;
      this._toggleEntrance();
    } else this._openWallAttached();
  }

  _updateWallControls() {
    if (!this._wallLayout || !this._hass) return;
    const call = this._callPresentation();
    const viewer = this._intercomViewerElement;
    const state = viewer?.wallControlState?.() || {};
    const fresh = this._hass.comelitStateFresh === true && !document.hidden && this._hass.comelitHostActive?.() !== false;
    const idle = call.state === "idle" && !call.active && !call.mediaAttached;
    const inCall = call.state === "in_call" || state.phase === "in_call";
    if (idle && !this._entranceIntent) this._selectedIntercomPanel = "entrance";
    const camera = this._cameraPresentation(this._intercomModel());
    const ringing = call.state === "ringing" && !inCall;
    const set = (action, visible, enabled, label, icon, pressed) => {
      const button = this.shadowRoot.querySelector(`[data-wall-action="${action}"]`);
      if (!button) return;
      button.hidden = !visible;
      button.disabled = !fresh || !enabled;
      button.querySelector("[data-wall-label]").textContent = label;
      if (button.dataset.icon !== icon) {
        button.querySelector("svg")?.remove();
        button.insertAdjacentHTML("afterbegin", this._wallIcon(icon));
        button.dataset.icon = icon;
      }
      if (pressed !== undefined) button.setAttribute("aria-pressed", String(pressed));
    };
    const mute = this._hass.comelitPanelMuteState?.() || {};
    const panel = this._hass.comelitPanel === true;
    set("answer", ringing, state.answer, "Ответить", "phone");
    set("listen", inCall || idle, state.listen, state.listening ? "Звук вкл." : state.rxPending ? "Звук …" : "Звук выкл.", state.rxRequested ? "volume" : "volumeOff", Boolean(state.rxRequested));
    set("mic", inCall || idle, state.mic, state.micOn ? "Микр. вкл." : state.micPending ? "Микр. …" : "Микр. выкл.", state.micOn ? "mic" : "micOff", Boolean(state.micOn || state.micPending));
    // Telegram closes the SDK only after either an explicit authorized
    // call end or this observer's own viewer-release acknowledgement.
    set("hangup", !idle, panel ? state.hangup : Boolean(this._hass.comelitCompactClose),
      !panel && !state.endCall ? "Закрыть" : ringing ? "Отклонить" : "Отбой", "end");
    const home = this.shadowRoot.querySelector("[data-wall-home]");
    // Only the local panel has a separate launcher action during a call.
    if (home) home.hidden = !panel && !idle && fresh;
    const cameras = this.shadowRoot.querySelector("[data-wall-cameras]");
    if (cameras) { cameras.hidden = !idle; cameras.disabled = !fresh; }
    const target = this.shadowRoot.querySelector("#intercom-viewer");
    if (idle && !viewer && !this._entranceIntent && target) {
      if (!camera.available) target.textContent = "Камера недоступна";
      else if (!target.textContent.trim() || target.textContent === "Камера недоступна" ||
          target.textContent === "Подключение камеры…" || target.textContent === "Ожидаем подключения" ||
          target.textContent === "Нажмите «Подключить видео»") target.textContent = this._entranceChecking
        ? "Подключение камеры…" : this._intercomChannelBusyLabel(this._intercomModel()) ||
          (this._wallPreviewAttempted ? "Видео недоступно" :
            this._hass?.comelitPanel === false && this._wallIdlePreviewReady()
              ? "Нажмите «Подключить видео»" : "Ожидаем подключения");
    }
    set("mute-ring", ringing && Boolean(this._hass.comelitPanelMute), !mute.disabled,
      mute.accepted ? "Запрос принят" : "Откл. звонок", "bell");
    const status = this.shadowRoot.querySelector("[data-wall-status]");
    if (status) status.textContent = !fresh ? "Связь недоступна" : [state.message,
      ringing && !viewer ? (this._wallRejoin ? "Повторное подключение…" :
        camera.channelState === "waiting" ? "Ожидаем медиасессию вызова" :
        "Ответ недоступен: нет подключения") : "",
      ringing ? mute.message : ""].filter(Boolean).join(" · ");
    const retry = this.shadowRoot.querySelector("[data-wall-retry]");
    if (retry) {
      const attempted = this._wallOpenedEvent === call.eventId;
      const idleRetry = idle && this._wallIdlePreviewReady() &&
        (this._wallPreviewAttempted || this._hass?.comelitPanel !== true);
      const attachedRetry = (attempted || call.state !== "ringing") &&
        call.panel === "entrance" && camera.channelState === "attached";
      retry.hidden = !(fresh && (state.videoRetry || (!viewer && !this._entranceIntent &&
        (idleRetry || attachedRetry))));
      retry.textContent = state.videoRetry ? "Повторить видео" :
        this._wallPreviewAttempted || !idle ? "Повторить подключение" : "Подключить видео";
    }
  }

  _renderIntercom() {
    if (!this._hass) {
      return '<div class="notice">Ожидание Home Assistant…</div>';
    }

    const model = this._intercomModel();
    const call = this._callPresentation();
    const listener =
      model.listenerStatus.state?.state ||
      (model.listenerStatus.entry ? "unknown" : "entity unavailable");
    const callPanelName = call.panel
      ? call.panel === "entrance"
        ? "Подъезд"
        : "Калитка"
      : "";

    if (call.active && (call.panel === "entrance" || call.panel === "gate")) {
      this._selectedIntercomPanel = call.panel;
    }

    const entranceSelected = this._selectedIntercomPanel === "entrance";
    const gateSelected = this._selectedIntercomPanel === "gate";
    const entranceLocked = this._panelLockedByCall("entrance", call);
    const gateLocked = this._panelLockedByCall("gate", call);

    const entranceDoor = this._doorPresentation("entrance", model, call);
    const gateDoor = this._doorPresentation("gate", model, call);
    const camera = this._cameraPresentation(model);
    const intercomChannelLabel = this._intercomChannelBusyLabel(model);

    const actionMessage = `
      <div
        data-door-action-message
        class="action-message ${this._doorActionMessage?.kind === "error" ? "error" : ""}"
      >${escapeHtml(this._doorActionMessage?.text || "")}</div>
    `;

    const selectedViewer = entranceSelected
      ? `
        <div class="intercom-viewer-block">
          <div class="viewer-toolbar">
            <strong>Камера подъезда</strong>
            <button
              class="secondary-action"
              data-intercom-camera-toggle
              ${camera.available && intercomChannelLabel === null ? "" : "disabled"}
            >${
              intercomChannelLabel !== null
                ? intercomChannelLabel
                : this._intercomViewerOpen ? "Скрыть камеру" : "Показать камеру"
            }</button>
          </div>
          ${camera.available
            ? '<div id="intercom-viewer" class="intercom-feed"></div>'
            : '<div id="intercom-viewer" class="intercom-feed notice compact">Камера подъезда сейчас недоступна.</div>'}
        </div>
      `
      : `
        <div class="intercom-viewer-block">
          <div class="viewer-toolbar">
            <strong>Камера калитки</strong>
          </div>
          <div class="intercom-feed notice compact">
            Отдельная камера калитки пока не опубликована интеграцией.
          </div>
        </div>
      `;

    return `
      <div class="call-banner ${call.active ? "active" : ""}">
        <strong data-call-state>${escapeHtml(call.label)}</strong>
        <span class="call-panel-name">
          <span data-call-panel>${escapeHtml(callPanelName)}</span>
          <span data-call-media>${call.mediaAttached ? " · видео активно" : ""}</span>
        </span>
      </div>

      <div class="intercom-grid">
        <section
          class="intercom-panel ${entranceSelected ? "selected-panel" : ""} ${call.active && call.panel === "entrance" ? "active-call" : ""} ${entranceLocked ? "call-locked" : ""}"
          data-intercom-panel="entrance"
        >
          <button
            class="panel-select"
            data-intercom-select="entrance"
            ${entranceLocked ? "disabled" : ""}
          >
            <span>Подъезд</span>
            <span class="panel-status">${escapeHtml(entranceDoor.status)}</span>
          </button>
          <button
            class="door-action"
            data-door-action="entrance"
            ${entranceDoor.disabled ? "disabled" : ""}
          >Открыть подъезд</button>
        </section>

        <section
          class="intercom-panel ${gateSelected ? "selected-panel" : ""} ${call.active && call.panel === "gate" ? "active-call" : ""} ${gateLocked ? "call-locked" : ""}"
          data-intercom-panel="gate"
        >
          <button
            class="panel-select"
            data-intercom-select="gate"
            ${gateLocked ? "disabled" : ""}
          >
            <span>Калитка</span>
            <span class="panel-status">${escapeHtml(gateDoor.status)}</span>
          </button>
          <button
            class="door-action"
            data-door-action="gate"
            ${gateDoor.disabled ? "disabled" : ""}
          >Открыть калитку</button>
        </section>
      </div>

      ${selectedViewer}
      ${actionMessage}

      <div class="meta runtime-status">
        Listener: <span data-listener-state>${escapeHtml(listener)}</span>
      </div>
    `;
  }

  _bindHandlers() {
    if (this._wallSurveillanceActive()) {
      this.shadowRoot.querySelector("[data-wall-home]")?.addEventListener("click", () => this._hass?.comelitCompactClose?.());
      this.shadowRoot.querySelector("[data-wall-intercom]")?.addEventListener("click", () => this._setActiveTab("intercom"));
    }
    if (this._wallLayout) {
      this.shadowRoot.querySelector("[data-wall-home]")?.addEventListener("click", () => this._hass?.comelitCompactClose?.());
      this.shadowRoot.querySelector("[data-wall-cameras]")?.addEventListener("click", () => {
        if (this._callPresentation().state === "idle" && this._hass?.comelitStateFresh === true) this._setActiveTab("surveillance");
      });
      this.shadowRoot.querySelector("[data-wall-retry]")?.addEventListener("click", () => this._retryWallVideo());
      for (const button of this.shadowRoot.querySelectorAll("[data-wall-action]")) {
        button.addEventListener("click", () => {
          if (button.disabled || this._hass?.comelitStateFresh !== true || document.hidden ||
              this._hass?.comelitHostActive?.() === false) return;
          if (button.dataset.wallAction === "mute-ring") this._hass.comelitPanelMute?.();
          else if (button.dataset.wallAction === "hangup" && !this._hass.comelitPanel)
            this._hass.comelitCompactClose?.(this._intercomViewerElement?.wallControlState?.().endCall === true);
          else this._intercomViewerElement?.wallAction?.(button.dataset.wallAction);
        });
      }
    }
    for (const button of this.shadowRoot.querySelectorAll("[data-tab]")) {
      button.addEventListener("click", () => {
        this._setActiveTab(button.dataset.tab);
      });
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-camera]")) {
      button.addEventListener("click", () => {
        const entityId = button.dataset.camera;
        const wall = this._wallSurveillanceActive();
        if (!entityId || (wall && (button.disabled || !this._wallSurveillanceCanOpen(entityId))) ||
            (entityId === this._selectedCamera && (!wall ||
              (this._wallSurveillanceArmed && this._viewerElement?.isConnected && !this._viewerElement._failed)))) return;
        if (wall) {
          this._stopPanelSurveillance();
          this._wallSurveillanceArmed = true;
        }

        this._selectedCamera = entityId;
        this._surveillanceViewerMode = "webcodecs";
        this._surveillanceViewerFallbackReason = undefined;
        for (const candidate of this.shadowRoot.querySelectorAll("[data-camera]")) {
          candidate.classList.toggle(
            "selected",
            candidate.dataset.camera === entityId,
          );
        }

        this._viewerGeneration += 1;
        this._viewerElement = undefined;
        const target = this.shadowRoot.querySelector("#viewer");
        if (target) {
          target.replaceChildren();
        }

        if (this._activeTab === "surveillance") {
          if (wall) this._updateWallSurveillanceControls();
          this._mountViewer(entityId);
        }
      });
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-intercom-select]")) {
      button.addEventListener("click", () => {
        const panel = button.dataset.intercomSelect;
        const call = this._callPresentation();
        if (
          panel !== "entrance" &&
          panel !== "gate"
        ) {
          return;
        }
        if (this._panelLockedByCall(panel, call)) {
          return;
        }
        if (panel !== this._selectedIntercomPanel) {
          this.endEntranceViewing();
        }
        this._selectedIntercomPanel = panel;
        this._doorActionMessage = undefined;
        this._render();
      });
    }

    const cameraToggle = this.shadowRoot.querySelector(
      "[data-intercom-camera-toggle]",
    );
    if (cameraToggle) {
      cameraToggle.addEventListener("click", () => this._toggleEntrance());
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-door-action]")) {
      button.addEventListener("click", () => {
        this._pressDoor(button.dataset.doorAction);
      });
    }
  }

  _canOpenEntrance(model) {
    return this._cameraPresentation(model).available &&
      this._activeTab === "intercom" &&
      this._selectedIntercomPanel === "entrance" &&
      !document.hidden &&
      this._hass?.comelitHostActive?.() !== false &&
      !this._intercomChannelBusy(model);
  }

  async _toggleEntrance() {
    if (this._intercomViewerOpen) {
      this.endEntranceViewing();
      this._updateDynamicState();
      return;
    }
    const initial = this._intercomModel();
    if (!this._canOpenEntrance(initial)) return;
    const requested = this._callPresentation();
    const refresh = this._hass.refreshComelitState;
    if (refresh && ["idle", "preview"].includes(this._cameraPresentation(initial).channelState)) {
      const generation = ++this._entranceResumeGeneration;
      this._entranceChecking = true;
      this._updateDynamicState();
      let states;
      try {
        states = await refresh();
      } catch (_) {
        // The adapter publishes the failed refresh in the current state.
      }
      if (generation !== this._entranceResumeGeneration) return;
      this._entranceChecking = false;
      this._updateDynamicState();
      if (!states) return;
    }
    const model = this._intercomModel();
    const camera = this._cameraPresentation(model);
    const call = this._callPresentation();
    if (!this._canOpenEntrance(model) ||
        (this._wallLayout && (this._hass.comelitStateFresh !== true || !this._wallForeground()))) {
      // Another authenticated viewer may have started the only native OPEN
      // while our fresh state was in flight. Preserve this explicit launch
      // intent until the server confirms the preview is joinable.
      if (this._wallLayout && this._wallForeground() &&
          this._hass.comelitStateFresh === true && call.state === "idle" &&
          !call.eventId && !call.mediaAttached &&
          camera.channelPhase === "starting") {
        this._wallPreviewTabRequested = true;
      }
      return;
    }
    if (call.state !== requested.state || call.eventId !== requested.eventId ||
        call.mediaAttached !== requested.mediaAttached) return;
    this._entranceIntent = {
      entityId: camera.entityId,
      eventId: camera.channelState === "attached" ? call.eventId : null,
      callState: call.state,
      callEventId: call.eventId,
      generation: ++this._intercomViewerGeneration,
    };
    this._entranceParkUntil = 0;
    this._mountIntercomViewer();
    this._updateDynamicState();
  }

  _leaveEntrance() {
    if (this._entranceChecking) this.endEntranceViewing();
    const intent = this._entranceIntent;
    const viewer = this._intercomViewerElement;
    // A quick return and another tab switch must not interrupt a pending park.
    if (!intent && viewer) return;
    if (!intent || !viewer?.liveSocket) {
      this.endEntranceViewing();
      return;
    }
    const socket = viewer.liveSocket;
    // Park admission needs the live WSS lease.
    viewer.blockPresentation(true);
    this._entranceIntent = undefined;
    const generation = ++this._intercomViewerGeneration;
    viewer.parkEntrance().then((park) => {
      if (
        generation !== this._intercomViewerGeneration ||
        viewer !== this._intercomViewerElement
      ) {
        return;
      }
      if (!intent.eventId && socket === viewer.liveSocket && park?.parked === true) {
        this._entranceParkUntil = Date.now() + park.timeout_seconds * 1000;
      }
      this.endEntranceViewing();
      this._updateDynamicState();
    });
  }

  async _setActiveTab(nextTab) {
    if (
      (
        nextTab !== "intercom" &&
        nextTab !== "surveillance" &&
        !(nextTab === "webcodecs" && this._webcodecsEnabled())
      ) ||
      nextTab === this._activeTab
    ) {
      return;
    }

    if (this._hass?.comelitCompactUI) {
      // Moving between Mini App surfaces must rebuild their separate chrome and
      // close any manual preview; never park microphone authorization.
      if (this._activeTab === "intercom") {
        if (this._callPresentation().state !== "idle") return;
        this.endEntranceViewing();
        this._entranceParkUntil = 0;
        this._wallPreviewEpochUsed = this._hass.comelitPreviewEpoch;
        this._hass.comelitRetirePreview?.();
      }
      if (this._activeTab === "surveillance") this._stopPanelSurveillance();
      if (nextTab === "surveillance") {
        if (this._hass.comelitStateFresh !== true || !this._wallForeground()) return;
        const cameras = this._surveillanceEntities();
        if (!cameras.some(camera => camera.entityId === this._selectedCamera && camera.available))
          this._selectedCamera = (cameras.find(camera => camera.available) || cameras[0])?.entityId;
        this._wallSurveillanceArmed = Boolean(this._selectedCamera);
        this._surveillanceViewerMode = "webcodecs";
        this._surveillanceViewerFallbackReason = undefined;
      }
      this._wallPreviewTabRequested = nextTab === "intercom";
      this._wallPreviewAttempted = false;
      this._activeTab = nextTab;
      this._forceFullRender = true;
      this._render();
      return;
    }
    if (this._activeTab === "intercom" && nextTab !== "intercom") {
      this._leaveEntrance();
    }

    this._activeTab = nextTab;

    for (const button of this.shadowRoot.querySelectorAll("[data-tab]")) {
      button.classList.toggle("active", button.dataset.tab === nextTab);
    }

    for (const panel of this.shadowRoot.querySelectorAll("[data-tab-panel]")) {
      panel.hidden = panel.dataset.tabPanel !== nextTab;
    }

    if (nextTab === "surveillance") {
      this._surveillanceViewerMode = "webcodecs";
      this._surveillanceViewerFallbackReason = undefined;
      if (this._selectedCamera && !this._viewerElement) {
        this._mountViewer(this._selectedCamera);
      }
    } else {
      // Ordinary surveillance viewing is not persistent. Release the hidden
      // surveillance viewer when leaving its tab so it does not keep an RTSP
      // stream alive in the background.
      this._viewerGeneration += 1;
      this._viewerElement = undefined;
      const target = this.shadowRoot.querySelector("#viewer");
      if (target) {
        target.replaceChildren();
      }
    }

    if (nextTab === "webcodecs") {
      this._mountWebCodecsViewer(this._webcodecsEntities());
    }

    this._updateDynamicState();
  }

  async _pressDoor(panel) {
    if (!this._hass || (panel !== "entrance" && panel !== "gate") ||
        (this._wallLayout && (this._hass.comelitStateFresh !== true || document.hidden ||
          this._hass.comelitHostActive?.() === false))) {
      return;
    }

    const model = this._intercomModel();
    const call = this._callPresentation();
    const door = this._doorPresentation(panel, model, call);
    const entityId = door.item.entry?.entity_id;

    if (door.disabled || !entityId) {
      this._doorActionMessage = {
        kind: "error",
        text: "Открытие сейчас недоступно.",
      };
      this._updateDynamicState();
      return;
    }

    this._doorActionInFlight.add(panel);
    this._doorActionMessage = undefined;
    this._updateDynamicState();

    try {
      // One explicit user press maps to exactly one semantic HA button press.
      // No automatic retry is allowed here.
      await this._hass.callService("button", "press", {
        entity_id: entityId,
      });
      this._doorActionMessage = {
        kind: "info",
        text:
          panel === "entrance"
            ? "Подъезд: отправлено. Физическое открытие не подтверждается интеграцией."
            : "Калитка: отправлено. Физическое открытие не подтверждается интеграцией.",
      };
    } catch (error) {
      this._doorActionMessage = {
        kind: "error",
        text: `Команда не выполнена: ${
          error instanceof Error ? error.message : String(error)
        }`,
      };
    } finally {
      this._doorActionInFlight.delete(panel);
      this._updateDynamicState();
    }
  }

  _updateDoorActionUi(model, call) {
    for (const button of this.shadowRoot.querySelectorAll("[data-door-action]")) {
      const panel = button.dataset.doorAction;
      if (panel !== "entrance" && panel !== "gate") {
        continue;
      }
      const door = this._doorPresentation(panel, model, call);
      button.disabled = door.disabled || (this._wallLayout && (this._hass.comelitStateFresh !== true ||
        document.hidden || this._hass.comelitHostActive?.() === false));
      const label = button.querySelector("[data-wall-label]") || button;
      label.textContent =
        door.inFlight
          ? "Отправка…"
          : panel === "entrance"
            ? "Открыть подъезд"
            : "Открыть калитку";

      const wallStatus = button.querySelector("[data-wall-door-status]");
      if (wallStatus) wallStatus.textContent = door.disabled ? door.status : "";
      const panelRoot = this.shadowRoot.querySelector(
        `[data-intercom-panel="${panel}"]`,
      );
      const status = panelRoot?.querySelector(".panel-status");
      if (status) {
        status.textContent = door.status;
      }
    }

    const message = this.shadowRoot.querySelector("[data-door-action-message]");
    if (message) {
      message.textContent = this._doorActionMessage?.text || "";
      message.classList.toggle(
        "error",
        this._doorActionMessage?.kind === "error",
      );
    }
  }

  requestMiniAppExit(endCall = false) {
    // This is intentionally not called from tab switch, visibility handlers,
    // component disconnect or the ordinary viewer close control.
    if (!this._hass?.comelitMiniApp) return null;
    const viewer = this._intercomViewerElement;
    const call = this._callPresentation();
    // Closing a hidden viewer must never imply that the call ended. Never
    // use an ordinary preview or another Ring's socket as a fallback.
    if (call.active || call.mediaAttached || call.state === "error") {
      if (!call.eventId || call.eventId !== viewer?.eventId) return Promise.resolve(false);
      return viewer.requestAppExit?.(endCall === true) ?? Promise.resolve(false);
    }
    return viewer?.requestAppExit?.() ?? null;
  }

  endEntranceViewing(message) {
    this._cancelWallRejoin();
    this._intercomViewerGeneration += 1;
    this._entranceResumeGeneration += 1;
    this._entranceIntent = undefined;
    this._entranceBlocked = false;
    this._entranceResuming = false;
    this._entranceChecking = false;
    const viewer = this._intercomViewerElement;
    this._intercomViewerElement = undefined;
    const target = this.shadowRoot?.querySelector("#intercom-viewer");
    target?.replaceChildren();
    viewer?.close?.();
    viewer?.blockPresentation?.(true);
    if (target && message) target.textContent = message;
  }

  _entranceIntentMatches(state = this._intercomModel().callState.state) {
    const intent = this._entranceIntent;
    const camera = this._intercomModel().entranceCamera;
    if (
      !intent ||
      intent.generation !== this._intercomViewerGeneration ||
      this._activeTab !== "intercom" ||
      this._selectedIntercomPanel !== "entrance" ||
      camera.entry?.entity_id !== intent.entityId ||
      !camera.state || camera.state.state === "unavailable"
    ) {
      return false;
    }
    const attrs = state?.attributes;
    if (!intent.eventId) {
      return state?.state === intent.callState && attrs?.media_attached === false &&
        (attrs.event_id || null) === intent.callEventId;
    }
    if (this._intercomViewerElement?.hangupPending) {
      return state?.state === "idle" || (attrs?.event_id === intent.eventId &&
        (ACTIVE_CALL_STATES.has(state?.state) || state?.state === "error"));
    }
    return (["ringing", "answering", "in_call"].includes(state?.state) ||
      attrs?.last_error === "answer_unconfirmed") && attrs?.panel === "entrance" &&
      attrs.event_id === intent.eventId && attrs.media_attached === true;
  }

  _pauseEntrance() {
    this._cancelWallRejoin();
    if (this._wallLayout) {
      if (Number.isInteger(this._hass?.comelitPreviewEpoch))
        this._wallPreviewEpochUsed = this._hass.comelitPreviewEpoch;
      this._wallPreviewTabRequested = false;
      // Do not retain an ordinary preview in any hidden Mini App.
      // An attached call is only presentation-blocked by the existing path.
      if ((this._entranceIntent && !this._entranceIntent.eventId) || this._entranceChecking) {
        this.endEntranceViewing();
      }
    }
    this._entranceResumeGeneration += 1;
    this._entranceNeedsRefresh = Boolean(this._hass?.refreshComelitState);
    this._entranceChecking = false;
    this._entranceResuming = false;
    if (this._entranceIntent) {
      this._entranceBlocked = true;
      this._intercomViewerElement?.blockPresentation(true);
    }
  }

  async _resumeEntrance() {
    if (document.hidden || this._entranceResuming ||
        this._hass?.comelitHostActive?.() === false ||
        (!this._entranceBlocked && !this._entranceNeedsRefresh)) return;
    this._entranceResuming = true;
    const generation = this._entranceResumeGeneration;
    const intent = this._entranceIntent;
    const viewer = this._intercomViewerElement;
    const socket = viewer?.liveSocket;
    const model = this._intercomModel();
    const entityId = model.callState.entry?.entity_id;
    const needsActivePreview = intent && !intent.eventId;
    let state, cameraState;
    this._updateDynamicState();
    try {
      const hass = this._hass;
      if (hass.refreshComelitState) {
        const states = await hass.refreshComelitState();
        state = states?.[entityId];
        cameraState = states?.[intent?.entityId];
      } else if (entityId) {
        [state, cameraState] = await Promise.all([
          hass.callApi("GET", `states/${encodeURIComponent(entityId)}`),
          needsActivePreview
            ? hass.callApi("GET", `states/${encodeURIComponent(intent.entityId)}`)
            : undefined,
        ]);
      }
    } catch (_) {
      // The frame stays blank unless a fresh read confirms this intent.
    }
    if (
      generation !== this._entranceResumeGeneration ||
      intent !== this._entranceIntent ||
      viewer !== this._intercomViewerElement
    ) return;
    this._entranceResuming = false;
    this._entranceNeedsRefresh = false;
    this._updateDynamicState();
    if (!intent) return;
    const previewActive = cameraState?.attributes?.media_phase === "active" &&
      cameraState.attributes.media_active === true;
    if (!state || !socket || viewer.liveSocket !== socket || !this._entranceIntentMatches(state) ||
        (needsActivePreview && !previewActive)) {
      this.endEntranceViewing("Видео недоступно.");
      this._updateDynamicState();
      return;
    }
    this._entranceBlocked = false;
    viewer.blockPresentation(false);
  }

  async _loadEntranceWebCodecs() {
    if (!customElements.get("miniapp-webcodecs-viewer")) {
      await import("./miniapp/webcodecs.js");
    }
  }

  async _mountIntercomViewer() {
    const target = this.shadowRoot?.querySelector("#intercom-viewer");
    const intent = this._entranceIntent;
    if (!target || !this._entranceIntentMatches()) return;

    target.textContent = "Подключение камеры подъезда…";
    try {
      await this._loadEntranceWebCodecs();
      if (
        intent !== this._entranceIntent ||
        !this._entranceIntentMatches() ||
        this._intercomViewerElement ||
        target !== this.shadowRoot.querySelector("#intercom-viewer")
      ) return;
      if (this._entranceBlocked || document.hidden ||
          (this._wallLayout && (!this._hass.comelitStateFresh ||
            this._hass?.comelitHostActive?.() === false || (!intent.eventId && !this._wallForeground())))) {
        this.endEntranceViewing();
        this._updateDynamicState();
        return;
      }
      const viewer = document.createElement("miniapp-webcodecs-viewer");
      // Presentation cannot grant panel credentials, decoder seed or the
      // panel's legacy audio pacing/constraints. The host selects these.
      viewer.compactControls = this._wallLayout;
      viewer.wallPanel = this._wallLayout && this._hass?.comelitPanel === true;
      viewer.embedded = true;
      viewer.eventId = intent.eventId;
      viewer.cameras = [{
        entityId: intent.entityId,
        name: "Камера подъезда",
        available: true,
        kind: "intercom_entrance",
      }];
      viewer.hass = this._hass;
      viewer.autoStart = true;
      viewer.addEventListener("comelit-webcodecs-terminal", (event) => {
        if (this._intercomViewerElement !== viewer) return;
        // A terminal for a viewer being parked still invalidates its reply.
        if (this._entranceIntent && intent !== this._entranceIntent) return;
        const reason = event.detail?.reason;
        const rejoin = this._wallLayout && intent.eventId && viewer.wallRejoinSafe &&
          ["attached_webcodecs_bootstrap_not_ready", "attached_webcodecs_decoder_init_failed",
            "attached_webcodecs_transport_closed"].includes(reason);
        const messages = {
          call_handoff: "Просмотр завершён из-за входящего вызова.",
          call_hangup: "Вызов завершён.",
          call_hangup_unconfirmed: "Завершение вызова не подтверждено.",
        };
        this.endEntranceViewing(reason === "intercom_transport_not_ready"
          ? undefined : messages[reason] || "Видео подъезда недоступно.");
        if (reason === "intercom_transport_not_ready" && this._hass.refreshComelitState) {
          this._entranceNeedsRefresh = true;
          this._resumeEntrance();
        }
        if (rejoin) this._scheduleWallRejoin(intent.eventId);
        this._updateDynamicState();
      });
      viewer.addEventListener("comelit-wall-controls", () => {
        if (this._intercomViewerElement === viewer) this._updateWallControls();
      });
      this._intercomViewerElement = viewer;
      target.replaceChildren(viewer);
      if (this._wallLayout) this._updateWallControls();
    } catch (_) {
      if (intent === this._entranceIntent) {
        this.endEntranceViewing("Видео подъезда недоступно.");
        this._updateDynamicState();
      }
    }
  }

  async _mountViewer(entityId) {
    const target = this.shadowRoot?.querySelector("#viewer");
    if (!target || !this._hass) return;
    const wall = this._wallSurveillanceActive();
    if (wall && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId))) {
      this._stopPanelSurveillance("Камера недоступна. Выберите камеру.");
      return;
    }

    if (
      this._selectedCamera === entityId &&
      this._canPreserveSurveillanceWebCodecsViewer()
    ) {
      this._viewerElement.hass = this._hass;
      return;
    }

    const generation = ++this._viewerGeneration;
    target.innerHTML = '<div class="notice">Подключение камеры…</div>';

    if (
      this._webcodecsSurveillancePrimary() &&
      this._surveillanceViewerMode !== "legacy" &&
      customElements.get("miniapp-webcodecs-viewer")
    ) {
      this._mountSurveillanceWebCodecsViewer(target, entityId, generation);
      return;
    }

    await this._mountLegacySurveillanceViewer(target, entityId, generation);
  }

  _mountSurveillanceWebCodecsViewer(target, entityId, generation) {
    const camera = this._surveillanceEntities()
      .find((candidate) => candidate.entityId === entityId);
    if (!camera || !camera.available) {
      this._mountLegacySurveillanceViewer(target, entityId, generation);
      return;
    }

    const viewer = document.createElement("miniapp-webcodecs-viewer");
    viewer.panelSurveillance = this._wallSurveillanceActive();
    viewer.embedded = true;
    viewer.cameras = [{
      entityId: camera.entityId,
      name: camera.name,
      available: camera.available,
      kind: "ordinary",
    }];
    viewer.hass = this._hass;
    viewer.autoStart = true;
    viewer.addEventListener("comelit-webcodecs-terminal", (event) => {
      if (
        generation !== this._viewerGeneration ||
        this._selectedCamera !== entityId ||
        this._activeTab !== "surveillance" ||
        (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId)))
      ) {
        return;
      }
      this._surveillanceViewerFallbackReason =
        String(event?.detail?.reason || "webcodecs_error");
      this._showSurveillanceLegacyFallback(entityId, generation);
    });

    if (
      generation !== this._viewerGeneration ||
      this._selectedCamera !== entityId ||
      this._activeTab !== "surveillance" ||
      (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId)))
    ) {
      return;
    }

    this._viewerElement = viewer;
    target.replaceChildren(viewer);
  }

  _showSurveillanceLegacyFallback(entityId, generation) {
    if (
      generation !== this._viewerGeneration ||
      this._selectedCamera !== entityId ||
      this._activeTab !== "surveillance" ||
      (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId)))
    ) {
      return;
    }
    const currentTarget = this.shadowRoot?.querySelector("#viewer");
    if (!currentTarget) {
      return;
    }

    const reason = String(
      this._surveillanceViewerFallbackReason || "webcodecs_error",
    );
    this._surveillanceViewerMode = "legacy";
    this._viewerElement = undefined;
    currentTarget.innerHTML = `
      <div class="notice">
        ${this._wallSurveillanceActive() ? "Подключаем резервный поток…" :
          `WebCodecs недоступен (${escapeHtml(reason)}). Переключение на резервный MSE/WebRTC/HLS…`}
      </div>
    `;

    // Replacing the embedded viewer disconnects and closes its WSS source
    // before the existing legacy MSE -> WebRTC -> HLS chain is mounted.
    queueMicrotask(() => {
      if (
        generation !== this._viewerGeneration ||
        this._selectedCamera !== entityId ||
        this._activeTab !== "surveillance" ||
        (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId))) ||
        this._surveillanceViewerMode !== "legacy"
      ) {
        return;
      }
      this._surveillanceViewerFallbackReason = undefined;
      this._mountViewer(entityId);
    });
  }

  async _mountLegacySurveillanceViewer(target, entityId, generation) {
    try {
      if (typeof window.loadCardHelpers !== "function") {
        throw new Error("loadCardHelpers unavailable");
      }

      const helpers = await window.loadCardHelpers();
      if (this._hass?.comelitCompactUI && (generation !== this._viewerGeneration ||
          !this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId))) return;
      const wall = this._wallSurveillanceActive();
      const viewer = await helpers.createCardElement({
        type: "picture-entity",
        entity: entityId,
        camera_view: "live",
        show_name: !wall,
        show_state: false,
        ...(wall ? {comelit_wall_surveillance: true} : {}),
      });

      if (
        generation !== this._viewerGeneration ||
        this._selectedCamera !== entityId ||
        this._activeTab !== "surveillance" ||
        (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId)))
      ) {
        return;
      }

      viewer.hass = this._hass;
      this._viewerElement = viewer;
      const currentTarget = this.shadowRoot?.querySelector("#viewer");
      if (!currentTarget) {
        return;
      }
      currentTarget.replaceChildren(viewer);
    } catch (error) {
      if (generation !== this._viewerGeneration ||
          (this._hass?.comelitCompactUI && (!this._wallSurveillanceArmed || !this._wallSurveillanceCanOpen(entityId)))) return;
      if (this._wallSurveillanceActive()) this._wallSurveillanceArmed = false;
      const currentTarget = this.shadowRoot?.querySelector("#viewer");
      if (currentTarget) {
        currentTarget.innerHTML = `
          <div class="notice error">
            Не удалось открыть резервный viewer камеры:
            ${escapeHtml(error instanceof Error ? error.message : error)}
          </div>
        `;
      }
    }
  }

  _mountWebCodecsViewer(cameras) {
    const target = this.shadowRoot?.querySelector("miniapp-webcodecs-viewer");
    if (!target || !this._webcodecsEnabled()) {
      return;
    }
    target.cameras = cameras;
    target.hass = this._hass;
    this._webcodecsViewerElement = target;
  }
}

if (!customElements.get(CARD_TAG)) {
  customElements.define(CARD_TAG, ComelitCard);
}

window.customCards = window.customCards || [];
if (!window.customCards.some((entry) => entry.type === "comelit-card")) {
  window.customCards.push({
    type: "comelit-card",
    name: "Comelit",
    description: "Домофон и стандартные Home Assistant камеры видеонаблюдения",
    preview: false,
  });
}
