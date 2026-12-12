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
    this._intercomViewerOpen = false;
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
    this._selectedIntercomPanel = "entrance";
    this._doorActionInFlight = new Set();
    this._doorActionMessage = undefined;
    this._rendered = false;
    this._focusedCallEventId = undefined;
    this._forceFullRender = false;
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

  setConfig(config) {
    if (!config || typeof config !== "object") {
      throw new Error("Comelit card configuration is required");
    }

    const defaultTab =
      config.default_tab === "surveillance" || config.default_tab === "webcodecs"
        ? config.default_tab
        : "intercom";
    const webcodecsEnabled = config.webcodecs?.enabled === true;
    const webcodecsIntercomPrimary =
      config.webcodecs?.intercom_primary === true;
    const webcodecsSurveillancePrimary =
      config.webcodecs?.surveillance_primary === true;

    this._config = {
      ...config,
      webcodecs: {
        ...(config.webcodecs || {}),
        enabled: webcodecsEnabled,
        intercom_primary: webcodecsIntercomPrimary,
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
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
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

    if (this._maybeFocusIncomingCall()) {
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
    const result = [...this._surveillanceEntities()];
    const model = this._intercomModel();
    const entry = model.entranceCamera.entry;
    if (entry?.entity_id) {
      const state = model.entranceCamera.state;
      result.unshift({
        entityId: entry.entity_id,
        name:
          state?.attributes?.friendly_name ||
          entry.name ||
          entry.original_name ||
          "Камера подъезда",
        state: state?.state || "unavailable",
        available: Boolean(state) && state.state !== "unavailable",
        kind: "intercom_entrance",
      });
    }
    return result;
  }

  _webcodecsEnabled() {
    return this._config.webcodecs?.enabled === true;
  }

  _webcodecsIntercomPrimary() {
    return this._config.webcodecs?.intercom_primary === true;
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

    return {
      state: callState,
      label: CALL_STATE_LABELS[callState] || callState,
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
    if (
      call.state !== "ringing" ||
      !call.eventId ||
      call.eventId === this._focusedCallEventId
    ) {
      return false;
    }

    this._focusedCallEventId = call.eventId;
    this._activeTab = "intercom";
    // A new authoritative Ring ends the previous viewing intent, even on
    // the same panel. Do not mount HLS or another viewer automatically.
    this._intercomViewerOpen = false;
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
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
      this._activeTab === "intercom" &&
      this._intercomViewerOpen &&
      this._selectedIntercomPanel === "entrance" &&
      this._intercomViewerMode === "webcodecs" &&
      this._webcodecsIntercomPrimary() &&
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

    this._viewerGeneration += 1;
    this._viewerElement = undefined;
    this._webcodecsViewerElement = undefined;
    this._intercomViewerGeneration += 1;
    this._intercomViewerElement = undefined;

    const cameras = this._hass ? this._surveillanceEntities() : [];
    if (
      this._selectedCamera &&
      !cameras.some((camera) => camera.entityId === this._selectedCamera)
    ) {
      this._selectedCamera = undefined;
    }
    if (!this._selectedCamera && cameras.length > 0) {
      this._selectedCamera = cameras[0].entityId;
    }

    const intercomContent = this._renderIntercom();
    const surveillanceContent = this._renderSurveillance(cameras);
    const webcodecsEnabled = this._webcodecsEnabled();
    const webcodecsContent = webcodecsEnabled
      ? this._renderWebCodecs()
      : "";

    this.shadowRoot.innerHTML = `
      <style>
        :host {
          display: block;
          --comelit-gap: 12px;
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
          opacity: 0.48;
        }

        .call-banner {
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
      </style>

      <ha-card>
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
      this._intercomViewerOpen
    ) {
      this._mountIntercomViewer();
    }

    if (this._activeTab === "surveillance" && this._selectedCamera) {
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

    if (this._viewerElement) {
      this._viewerElement.hass = this._hass;
    }
    if (this._intercomViewerElement) {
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
        : "";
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
    }

    this._updateDoorActionUi(model, call);

    const cameraToggle = this.shadowRoot.querySelector(
      "[data-intercom-camera-toggle]",
    );
    if (cameraToggle) {
      const camera = this._cameraPresentation(model);
      const channelLabel = this._intercomChannelBusyLabel(model);
      cameraToggle.disabled = !camera.available || channelLabel !== null;
      cameraToggle.textContent =
        channelLabel !== null
          ? channelLabel
          : this._intercomViewerMode === "ended"
            ? "Открыть камеру заново"
            : this._intercomViewerOpen
              ? "Скрыть камеру"
              : "Показать камеру";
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
      if (call?.state === "idle" && callAttrs.media_attached === false) {
        channelState = "idle";
      } else if (
        call?.state === "ringing" &&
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
        channelState = recovered ? "idle" : "error";
      }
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
    const ownsViewer =
      this._intercomViewerMode !== "ended" && this._intercomViewerOpen;
    return !["idle", "attached"].includes(camera.channelState) && !ownsViewer;
  }

  _intercomChannelBusyLabel(model) {
    if (!this._intercomChannelBusy(model)) {
      return null;
    }
    const camera = this._cameraPresentation(model);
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
                : this._intercomViewerMode === "ended"
                  ? "Открыть камеру заново"
                  : this._intercomViewerOpen
                    ? "Скрыть камеру"
                    : "Показать камеру"
            }</button>
          </div>
          ${camera.available
            ? this._intercomViewerOpen
              ? '<div id="intercom-viewer"></div>'
              : '<div class="notice compact">Видео запускается только после нажатия «Показать камеру».</div>'
            : '<div class="notice compact">Камера подъезда сейчас недоступна.</div>'}
        </div>
      `
      : `
        <div class="intercom-viewer-block">
          <div class="viewer-toolbar">
            <strong>Камера калитки</strong>
          </div>
          <div class="notice compact">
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
    for (const button of this.shadowRoot.querySelectorAll("[data-tab]")) {
      button.addEventListener("click", () => {
        this._setActiveTab(button.dataset.tab);
      });
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-camera]")) {
      button.addEventListener("click", () => {
        const entityId = button.dataset.camera;
        if (!entityId || entityId === this._selectedCamera) {
          return;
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
          this._intercomViewerOpen = false;
          this._intercomViewerMode = "webcodecs";
          this._intercomViewerFallbackReason = undefined;
          this._intercomEndedReason = undefined;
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
      cameraToggle.addEventListener("click", () => {
        const model = this._intercomModel();
        const camera = this._cameraPresentation(model);
        if (!camera.available || this._selectedIntercomPanel !== "entrance") {
          return;
        }
        if (this._intercomChannelBusy(model)) {
          // The upstream owner has not confirmed its release yet.  Never start
          // a second session and never guess a delay: the button re-arms from
          // the media manager's own state.
          return;
        }
        if (this._intercomViewerMode === "ended") {
          // One explicit click re-opens the camera after a call hand-off.
          this._intercomViewerMode = "webcodecs";
          this._intercomViewerFallbackReason = undefined;
          this._intercomEndedReason = undefined;
          this._intercomViewerOpen = true;
          this._render();
          return;
        }
        if (!this._intercomViewerOpen) {
          this._intercomViewerMode = "webcodecs";
          this._intercomViewerFallbackReason = undefined;
          this._intercomEndedReason = undefined;
        }
        this._intercomViewerOpen = !this._intercomViewerOpen;
        this._render();
      });
    }

    for (const button of this.shadowRoot.querySelectorAll("[data-door-action]")) {
      button.addEventListener("click", () => {
        this._pressDoor(button.dataset.doorAction);
      });
    }
  }

  async _parkAndDisconnectIntercomViewer() {
    if (
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance" ||
      !this._intercomViewerElement
    ) {
      return;
    }

    const viewer = this._intercomViewerElement;
    if (
      this._intercomViewerMode === "webcodecs" &&
      viewer.tagName?.toLowerCase() === "miniapp-webcodecs-viewer" &&
      typeof viewer.parkEntrance === "function"
    ) {
      // Acquire the bounded server-side warm lease before removing the viewer
      // from the DOM. If parking fails we still disconnect: the existing WSS
      // lease then tears the Comelit media session down normally, so return to
      // Entrance is merely cold rather than leaving two browser video streams.
      try {
        await viewer.parkEntrance();
      } catch (_) {
        // Best-effort UX optimization only; normal teardown remains safe.
      }
    }

    this._intercomViewerGeneration += 1;
    this._intercomViewerElement = undefined;
    const target = this.shadowRoot.querySelector("#intercom-viewer");
    if (target) {
      target.replaceChildren();
    }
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

    if (this._activeTab === "intercom" && nextTab !== "intercom") {
      await this._parkAndDisconnectIntercomViewer();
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

      if (
        nextTab === "intercom" &&
        this._intercomViewerOpen &&
        this._selectedIntercomPanel === "entrance" &&
        !this._intercomViewerElement
      ) {
        this._mountIntercomViewer();
      }
    }

    if (nextTab === "webcodecs") {
      this._mountWebCodecsViewer(this._webcodecsEntities());
    }

    this._updateDynamicState();
  }

  async _pressDoor(panel) {
    if (!this._hass || (panel !== "entrance" && panel !== "gate")) {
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
            ? "Команда открытия подъезда отправлена. Физическое открытие не подтверждается интеграцией."
            : "Команда открытия калитки отправлена. Физическое открытие не подтверждается интеграцией.",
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
      button.disabled = door.disabled;
      button.textContent =
        door.inFlight
          ? "Отправка…"
          : panel === "entrance"
            ? "Открыть подъезд"
            : "Открыть калитку";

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

  async _mountIntercomViewer() {
    const target = this.shadowRoot?.querySelector("#intercom-viewer");
    if (
      !target ||
      !this._hass ||
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance"
    ) {
      return;
    }

    if (this._intercomViewerMode === "ended") {
      // The previous session ended on a call hand-off or because the media
      // channel was still owned. Keep that state until the user explicitly
      // opens the camera again.
      if (!target.querySelector("[data-call-handoff]")) {
        target.innerHTML = this._intercomEndedNotice();
      }
      return;
    }

    const model = this._intercomModel();
    const camera = this._cameraPresentation(model);
    if (!camera.entityId || !camera.available) {
      target.innerHTML = '<div class="notice compact">Камера подъезда недоступна.</div>';
      return;
    }

    const generation = ++this._intercomViewerGeneration;
    target.innerHTML = '<div class="notice compact">Подключение камеры подъезда…</div>';

    if (
      this._webcodecsIntercomPrimary() &&
      this._intercomViewerMode !== "legacy" &&
      customElements.get("miniapp-webcodecs-viewer")
    ) {
      this._mountIntercomWebCodecsViewer(target, camera, generation);
      return;
    }

    await this._mountLegacyIntercomViewer(target, camera, generation);
  }

  _mountIntercomWebCodecsViewer(target, camera, generation) {
    const viewer = document.createElement("miniapp-webcodecs-viewer");
    viewer.embedded = true;
    viewer.cameras = [{
      entityId: camera.entityId,
      name: "Камера подъезда",
      available: camera.available,
      kind: "intercom_entrance",
    }];
    viewer.hass = this._hass;
    viewer.autoStart = true;
    viewer.addEventListener("comelit-webcodecs-terminal", (event) => {
      if (
        generation !== this._intercomViewerGeneration ||
        !this._intercomViewerOpen ||
        this._selectedIntercomPanel !== "entrance"
      ) {
        return;
      }
      this._intercomViewerFallbackReason =
        String(event?.detail?.reason || "webcodecs_error");
      if (this._intercomViewerFallbackReason === "call_handoff") {
        this._showIntercomCallHandoff(generation);
        return;
      }
      if (this._intercomViewerFallbackReason === "intercom_media_busy") {
        // The channel was still owned when the reopen started. Never fall back
        // to HLS here: that would open a second consumer on the same upstream.
        this._showIntercomChannelBusy(generation);
        return;
      }
      if (
        this._intercomViewerFallbackReason ===
        "attached_webcodecs_transport_closed"
      ) {
        return;
      }
      this._showIntercomLegacyFallback(generation);
    });

    if (
      generation !== this._intercomViewerGeneration ||
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance"
    ) {
      return;
    }

    this._intercomViewerElement = viewer;
    target.replaceChildren(viewer);
  }

  _intercomEndedNotice() {
    if (this._intercomEndedReason === "intercom_media_busy") {
      return `
        <div class="notice compact" data-call-handoff data-ended-reason="intercom_media_busy">
          Канал камеры ещё освобождается. Открытие станет доступно после подтверждённого освобождения.
        </div>
      `;
    }
    return `
      <div class="notice compact" data-call-handoff data-ended-reason="call_handoff">
        Просмотр завершён из-за входящего вызова.
      </div>
    `;
  }

  _showIntercomCallHandoff(generation) {
    if (
      generation !== this._intercomViewerGeneration ||
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance"
    ) {
      return;
    }
    const currentTarget = this.shadowRoot?.querySelector("#intercom-viewer");
    if (!currentTarget) {
      return;
    }
    // The native handoff ended the old source. Close the old viewing intent
    // even if the authoritative Ring state update has not arrived yet.
    this._intercomViewerOpen = false;
    this._intercomViewerMode = "webcodecs";
    this._intercomViewerFallbackReason = undefined;
    this._intercomEndedReason = undefined;
    this._forceFullRender = true;
    this._render();
  }

  _showIntercomChannelBusy(generation) {
    if (
      generation !== this._intercomViewerGeneration ||
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance"
    ) {
      return;
    }
    const currentTarget = this.shadowRoot?.querySelector("#intercom-viewer");
    if (!currentTarget) {
      return;
    }
    // The reopen raced the previous teardown. Stay ended and explain it; the
    // legacy HLS fallback would start a second consumer of the same channel.
    this._intercomViewerMode = "ended";
    this._intercomEndedReason = "intercom_media_busy";
    this._intercomViewerElement = undefined;
    currentTarget.innerHTML = this._intercomEndedNotice();
  }

  _showIntercomLegacyFallback(generation) {
    if (
      generation !== this._intercomViewerGeneration ||
      !this._intercomViewerOpen ||
      this._selectedIntercomPanel !== "entrance"
    ) {
      return;
    }
    const currentTarget = this.shadowRoot?.querySelector("#intercom-viewer");
    if (!currentTarget) {
      return;
    }

    const reason = String(
      this._intercomViewerFallbackReason || "webcodecs_error",
    );
    this._intercomViewerMode = "legacy";
    this._intercomViewerElement = undefined;
    currentTarget.innerHTML = `
      <div class="notice compact">
        WebCodecs недоступен (${escapeHtml(reason)}).
        Переключение на резервный HLS…
      </div>
    `;

    // Replacing the embedded viewer disconnects it first, which closes the WSS
    // client. The Mini App HLS endpoint then waits for the server-side
    // miniapp_webcodecs lease cleanup before it may create an HLS session.
    queueMicrotask(() => {
      if (
        generation !== this._intercomViewerGeneration ||
        !this._intercomViewerOpen ||
        this._selectedIntercomPanel !== "entrance" ||
        this._intercomViewerMode !== "legacy"
      ) {
        return;
      }
      this._intercomViewerFallbackReason = undefined;
      this._intercomEndedReason = undefined;
      this._mountIntercomViewer();
    });
  }

  async _mountLegacyIntercomViewer(target, camera, generation) {
    try {
      if (typeof window.loadCardHelpers !== "function") {
        throw new Error("loadCardHelpers unavailable");
      }

      const helpers = await window.loadCardHelpers();
      const viewer = await helpers.createCardElement({
        type: "picture-entity",
        entity: camera.entityId,
        camera_view: "live",
        show_name: false,
        show_state: false,
      });

      if (
        generation !== this._intercomViewerGeneration ||
        !this._intercomViewerOpen ||
        this._selectedIntercomPanel !== "entrance"
      ) {
        return;
      }

      viewer.hass = this._hass;
      this._intercomViewerElement = viewer;
      const currentTarget = this.shadowRoot?.querySelector("#intercom-viewer");
      if (currentTarget) {
        currentTarget.replaceChildren(viewer);
      }
    } catch (error) {
      if (generation !== this._intercomViewerGeneration) {
        return;
      }
      const currentTarget = this.shadowRoot?.querySelector("#intercom-viewer");
      if (currentTarget) {
        currentTarget.innerHTML = `
          <div class="notice compact error">
            Не удалось открыть камеру подъезда:
            ${escapeHtml(error instanceof Error ? error.message : error)}
          </div>
        `;
      }
    }
  }

  async _mountViewer(entityId) {
    const target = this.shadowRoot?.querySelector("#viewer");
    if (!target || !this._hass) {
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
        this._activeTab !== "surveillance"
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
      this._activeTab !== "surveillance"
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
      this._activeTab !== "surveillance"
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
        WebCodecs недоступен (${escapeHtml(reason)}).
        Переключение на резервный MSE/WebRTC/HLS…
      </div>
    `;

    // Replacing the embedded viewer disconnects and closes its WSS source
    // before the existing legacy MSE -> WebRTC -> HLS chain is mounted.
    queueMicrotask(() => {
      if (
        generation !== this._viewerGeneration ||
        this._selectedCamera !== entityId ||
        this._activeTab !== "surveillance" ||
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
      const viewer = await helpers.createCardElement({
        type: "picture-entity",
        entity: entityId,
        camera_view: "live",
        show_name: true,
        show_state: false,
      });

      if (
        generation !== this._viewerGeneration ||
        this._selectedCamera !== entityId ||
        this._activeTab !== "surveillance"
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
      if (generation !== this._viewerGeneration) {
        return;
      }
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
