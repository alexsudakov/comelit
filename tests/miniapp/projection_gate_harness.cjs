// Chain harness: Mini App projection -> host.js adapter -> Comelit Card gate.
//
// The card source is the production file; the adapter mirrors host.js
// buildHassAdapter() (pinned by test_miniapp_projection_gate.py); the model and
// the gate come from the card's own _intercomModel() / _cameraPresentation() /
// _intercomChannelBusyLabel() -- the same functions the render and the click
// guard consume.  Rendering itself is out of scope here (DOM stubs match the
// existing contract harness).
const fs = require("fs");
const path = require("path");
const assert = require("node:assert/strict");

class HTMLElementStub {
  attachShadow() {
    this.shadowRoot = {
      innerHTML: "",
      querySelector() {
        return null;
      },
      querySelectorAll() {
        return [];
      },
      appendChild() {},
      replaceChildren() {},
    };
  }
}
globalThis.HTMLElement = HTMLElementStub;
globalThis.customElements = {
  define() {},
  get() {
    return undefined;
  },
};
globalThis.document = Object.assign(new EventTarget(), {
  createElement() {
    return {};
  },
});
globalThis.window = Object.assign(new EventTarget(), {customCards: []});

const src =
  fs.readFileSync(process.argv[2], "utf8") + "\nglobalThis.__Card = ComelitCard;";
(0, eval)(src);

const fixture = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

function adapterFor(payload) {
  return {
    states: payload.states || {},
    callWS: async (message) => {
      if (message?.type === "config/entity_registry/list") {
        return payload.entity_registry || [];
      }
      if (message?.type === "config/label_registry/list") {
        return payload.label_registry || [];
      }
      throw new Error("Unsupported Mini App callWS: " + String(message?.type));
    },
    callService: async () => {
      throw new Error("unexpected service call");
    },
  };
}

function readGate(card) {
  const model = card._intercomModel();
  const camera = card._cameraPresentation(model);
  const label = card._intercomChannelBusyLabel(model);
  const text =
    label !== null
      ? label
      : card._intercomViewerOpen ? "Скрыть камеру" : "Показать камеру";
  return {
    channelState: camera.channelState,
    channelPhase: camera.channelPhase,
    available: camera.available,
    label,
    text,
    disabled: !camera.available || label !== null,
  };
}

async function main() {
  const out = [];
  for (const testCase of fixture.cases) {
    const card = new globalThis.__Card();
    // DOM-only side effects: the gate predicates under test do not touch them.
    card._render = () => {};
    card._maybeFocusIncomingCall = () => {};
    card._hass = adapterFor(testCase.bootstrap);
    await card._loadRegistries();
    const before = readGate(card);
    // Periodic /state refresh, applied the way host.js applies it.
    card._hass = adapterFor({
      ...testCase.bootstrap,
      states: testCase.state.states,
    });
    const after = readGate(card);
    out.push({
      name: testCase.name,
      before,
      after,
      registryError: card._registryError ?? null,
      viewerOpen: card._intercomViewerOpen === true,
    });
  }
  const log = console.log;
  try {
    console.log = () => {};
    await checkEntranceLifecycle();
  } finally {
    console.log = log;
  }
  process.stdout.write(JSON.stringify(out));
}

function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((ok, fail) => { resolve = ok; reject = fail; });
  return {promise, resolve, reject};
}

const tick = () => new Promise((resolve) => setImmediate(resolve));

async function checkEntranceLifecycle() {
  const elements = new Map();
  customElements.get = (name) => elements.get(name);
  customElements.define = (name, ctor) => elements.set(name, ctor);
  globalThis.CustomEvent = class extends Event {
    constructor(type, options) {
      super(type, options);
      this.detail = options.detail;
    }
  };
  globalThis.location = {protocol: "https:", host: "ha.example.invalid"};
  let draws = 0;
  let clears = 0;
  let decoderCreations = 0;
  const canvas = {
    getContext: () => ({drawImage: () => draws++, clearRect: () => clears++}),
  };
  const sockets = [];
  globalThis.WebSocket = class {
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
      this.url = url;
      this.readyState = 0;
      sockets.push(this);
    }
    open() { this.readyState = WebSocket.OPEN; this.onopen(); }
    send(command) { this.command = JSON.parse(command); }
    close() { this.readyState = WebSocket.CLOSED; this.onclose?.(); }
    text(message) { this.onmessage({data: JSON.stringify(message)}); }
  };
  globalThis.VideoDecoder = class {
    static async isConfigSupported() { return {supported: true}; }
    constructor(callbacks) { Object.assign(this, callbacks); decoderCreations++; }
    configure() {}
    close() {}
  };
  globalThis.EncodedVideoChunk = class {};
  (0, eval)(fs.readFileSync(path.join(path.dirname(process.argv[2]), "miniapp/webcodecs.js"), "utf8"));

  document.createElement = (name) => {
    const viewer = new (elements.get(name))();
    viewer.tagName = name;
    viewer._render = () => {};
    viewer.shadowRoot.querySelector = (selector) => selector === "[data-canvas]" ? canvas : null;
    const events = new EventTarget();
    viewer.addEventListener = events.addEventListener.bind(events);
    viewer.dispatchEvent = events.dispatchEvent.bind(events);
    return viewer;
  };

  const camera = "camera.comelit_entrance";
  const callEntity = "sensor.comelit_call_state";
  const idle = {state: "idle", attributes: {media_attached: false}};
  const ringing = (eventId, attrs = {}) => ({
    state: "ringing",
    attributes: {panel: "entrance", event_id: eventId, media_attached: true, ...attrs},
  });
  const button = new EventTarget();
  const target = {
    child: null,
    replaceChildren(child = null) {
      if (this.child) {
        this.child.isConnected = false;
        this.child.disconnectedCallback();
      }
      this.child = child;
      if (child) {
        child.isConnected = true;
        child.connectedCallback();
      }
    },
    contains(child) { return this.child === child; },
  };
  const card = new globalThis.__Card();
  card.shadowRoot.querySelector = (selector) => ({
    "#intercom-viewer": target,
    "[data-intercom-camera-toggle]": button,
  })[selector] || null;
  card._render = () => { card._rendered = true; card._updateDynamicState(); };
  card._registryLoaded = true;
  card._entityRegistry = [
    {entity_id: camera, platform: "comelit", unique_id: "comelit_entrance_camera"},
    {entity_id: callEntity, platform: "comelit", unique_id: "comelit_call_state"},
    {entity_id: "sensor.listener", platform: "comelit", unique_id: "comelit_listener_status"},
  ];
  card._bindHandlers();
  const click = () => button.dispatchEvent(new Event("click"));
  const initialCamera = {state: "idle", attributes: {media_phase: "inactive", media_active: false}};
  const refresh = (state, cameraState = initialCamera) => {
    card.hass = {
      ...card._hass,
      comelitMiniApp: true,
      states: {
        [camera]: cameraState,
        [callEntity]: state,
        "sensor.listener": {state: "ready", attributes: {preview_transport_ready: true}},
      },
    };
  };
  const open = async (eventId) => {
    const count = sockets.length;
    click();
    await tick();
    assert.equal(sockets.length, count + 1);
    const socket = sockets.at(-1);
    socket.open();
    assert.deepEqual(socket.command, {
      type: "webcodecs", value: "h264", ...(eventId ? {event_id: eventId} : {}),
    });
    return socket;
  };
  const closed = (socket) => {
    assert.equal(socket.readyState, WebSocket.CLOSED);
    assert.equal(card._intercomViewerOpen, false);
    assert.equal(target.child, null);
  };
  const hello = {type: "hello", protocol: 2, codec: "avc1.42C01E"};
  refresh(ringing("ring-a"));
  const original = await open("ring-a");
  const oldViewer = target.child;
  refresh(ringing("ring-b"));
  closed(original);
  const next = await open("ring-b");
  oldViewer.dispatchEvent(new CustomEvent("comelit-webcodecs-terminal", {detail: {reason: "source_eof"}}));
  original.text({type: "eos", reason: "source_eof"});
  assert.equal(card._intercomViewerOpen, true);
  assert.equal(next.readyState, WebSocket.OPEN);
  target.child.parkEntrance = async () => null;
  await card._setActiveTab("surveillance");
  closed(next);
  refresh(ringing("ring-b"));
  assert.equal(card._activeTab, "surveillance");
  await card._setActiveTab("intercom");
  assert.equal(card._intercomViewerOpen, false);

  for (const reason of [
    "source_eof", "duration_limit", "call_handoff", "session_cleanup_timeout",
    "attached_webcodecs_transport_closed", "source_open_failed", "intercom_media_busy",
    "session_limit", "startup_timeout", "manual_stop", "ws_closed",
  ]) {
    const socket = await open("ring-b");
    if (reason === "source_eof") {
      // EOF after decoded frames must terminate too.
      target.child._stats.frames = 1;
    }
    if (reason === "ws_closed") socket.close();
    else if (reason === "manual_stop" || reason === "startup_timeout") target.child._stop(reason, true);
    else if (["source_eof", "duration_limit", "call_handoff"].includes(reason)) {
      socket.text({type: "eos", reason});
    } else socket.text({type: "error", code: reason});
    closed(socket);
  }

  for (const state of [
    idle,
    {...ringing("ring-b"), state: "error"},
    {...ringing("ring-b"), state: "ending"},
    ringing("ring-b", {panel: "gate"}),
    ringing("ring-b", {media_attached: false}),
  ]) {
    refresh(ringing("ring-b"));
    const socket = await open("ring-b");
    refresh(state);
    closed(socket);
  }
  refresh(ringing("ring-b"));
  let socket = await open("ring-b");
  click();
  closed(socket);
  socket = await open("ring-b");
  card.setConfig({});
  closed(socket);
  socket = await open("ring-b");
  card.disconnectedCallback();
  closed(socket);

  const moduleLoad = deferred();
  card._loadEntranceWebCodecs = () => moduleLoad.promise;
  click();
  click();
  const beforeMount = sockets.length;
  moduleLoad.resolve();
  await tick();
  assert.equal(sockets.length, beforeMount);
  assert.equal(target.child, null);
  delete card._loadEntranceWebCodecs;

  const signature = deferred();
  card._hass.comelitMiniApp = false;
  card._hass.callWS = (message) => {
    assert.equal(message.type, "auth/sign_path");
    assert.equal(message.expires, 10);
    return signature.promise;
  };
  click();
  await tick();
  click();
  signature.resolve({path: "/api/comelit/entrance/camera.comelit_entrance/webcodecs?authSig=late"});
  await tick();
  assert.equal(sockets.length, beforeMount);
  refresh(ringing("ring-b"));

  socket = await open("ring-b");
  const lateDecoder = deferred();
  const support = VideoDecoder.isConfigSupported;
  VideoDecoder.isConfigSupported = () => lateDecoder.promise;
  const beforeDecoder = decoderCreations;
  socket.text(hello);
  click();
  lateDecoder.resolve({supported: true});
  await tick();
  assert.equal(decoderCreations, beforeDecoder);
  closed(socket);
  VideoDecoder.isConfigSupported = support;

  socket = await open("ring-b");
  socket.text(hello);
  await tick();
  const viewer = target.child;
  const frame = () => ({displayWidth: 1, displayHeight: 1, close() {}});
  const lateOutput = viewer._decoder.output;
  lateOutput(frame());
  const beforeBackground = draws;
  const beforeClear = clears;
  document.hidden = true;
  card._onEntranceVisibility();
  assert.ok(clears > beforeClear);
  lateOutput(frame());
  assert.equal(draws, beforeBackground);
  const stateRead = deferred();
  let reads = 0;
  card._hass.callApi = () => { reads++; return stateRead.promise; };
  document.hidden = false;
  card._onEntranceVisibility();
  card._onEntrancePageShow();
  // A poll applying the pre-resume projection cannot unblock the canvas.
  refresh(ringing("ring-b"));
  lateOutput(frame());
  assert.equal(draws, beforeBackground);
  assert.equal(reads, 1);
  stateRead.resolve(ringing("ring-b"));
  await tick();
  lateOutput(frame());
  assert.equal(draws, beforeBackground + 1);

  for (const outcome of ["denied", "ended", "closed"]) {
    if (!card._intercomViewerOpen) socket = await open("ring-b");
    card._pauseEntrance();
    const read = deferred();
    card._hass.callApi = () => read.promise;
    const resume = card._resumeEntrance();
    if (outcome === "denied") read.reject(new Error("state read denied"));
    else if (outcome === "ended") read.resolve(idle);
    else {
      socket.readyState = WebSocket.CLOSED;
      read.resolve(ringing("ring-b"));
    }
    await resume;
    closed(socket);
  }
  lateOutput(frame());
  assert.equal(draws, beforeBackground + 1);

  refresh(idle);
  socket = await open();
  const park = deferred();
  target.child.parkEntrance = () => park.promise;
  await card._setActiveTab("surveillance");
  assert.equal(socket.readyState, WebSocket.OPEN);
  park.resolve({parked: true, timeout_seconds: 60});
  await tick();
  closed(socket);
  await card._setActiveTab("intercom");
  const active = {state: "idle", attributes: {
    media_phase: "active", media_active: true, media_preview_joinable: true,
  }};
  refresh(idle, active);
  assert.equal(readGate(card).disabled, false);
  socket = await open();
  click();
  closed(socket);

  refresh(idle);
  socket = await open();
  target.child.parkEntrance = async () => ({parked: true, timeout_seconds: 60});
  await card._setActiveTab("surveillance");
  await tick();
  await card._setActiveTab("intercom");
  card._entranceParkUntil = Date.now() - 1;
  refresh(idle, active);
  // A local timer is not authority: another viewer may still own the preview.
  assert.equal(readGate(card).disabled, false);
  refresh(idle, {state: "idle", attributes: {...active.attributes, media_preview_joinable: false}});
  assert.equal(readGate(card).disabled, true);
  refresh(idle);
  socket = await open();
  const latePark = deferred();
  target.child.parkEntrance = () => latePark.promise;
  await card._setActiveTab("surveillance");
  refresh(ringing("ring-c"));
  closed(socket);
  const attached = await open("ring-c");
  latePark.resolve({parked: true, timeout_seconds: 60});
  await tick();
  assert.equal(card._entranceParkUntil, 0);
  assert.equal(attached.readyState, WebSocket.OPEN);
  const deniedPark = deferred();
  const parkRequests = [];
  card._hass.comelitMiniApp = false;
  card._hass.callApi = (...args) => {
    parkRequests.push(args);
    return deniedPark.promise;
  };
  await card._setActiveTab("surveillance");
  await card._setActiveTab("intercom");
  await card._setActiveTab("surveillance");
  assert.equal(attached.readyState, WebSocket.OPEN);
  assert.deepEqual(parkRequests, [
    ["POST", "comelit/entrance/camera.comelit_entrance/webcodecs?event_id=ring-c"],
  ]);
  deniedPark.reject(new Error("park denied"));
  await tick();
  closed(attached);
  assert.equal(card._entranceParkUntil, 0);
}

main().catch((error) => {
  console.error(error);
  process.exit(1);
});
