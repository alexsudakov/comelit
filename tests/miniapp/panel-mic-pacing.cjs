"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Exercise the exact production viewer with a deterministic clock and a
// WebSocket that buffers synchronously, as Chromium does. No media device,
// network, physical call, or actual audio playback is needed.
function fixture(sampleRate = 44100, worklet = null) {
  let now = 100, next = 0, Viewer;
  const timers = new Map(), frames = [], commands = [];
  const document = {hidden: false};
  const setTimeout = (fn, delay) => {
    const id = ++next;
    timers.set(id, {at: now + Math.max(0, delay), fn});
    return id;
  };
  const clearTimer = id => timers.delete(id);
  const advance = target => {
    assert.ok(target >= now);
    for (let count = 0; count < 10000; count++) {
      const due = [...timers].filter(([, t]) => t.at <= target).sort((a,b) => a[1].at-b[1].at)[0];
      if (!due) { now = target; return; }
      timers.delete(due[0]);
      now = Math.max(now, due[1].at);
      due[1].fn();
    }
    throw new Error("Unbounded audio scheduling");
  };
  const browser = {document, HTMLElement: class {}, customElements: {get: () => undefined, define: (_, value) => {Viewer = value;}},
    WebSocket: {OPEN: 1}, performance: {now: () => now}, setTimeout,
    clearTimeout: clearTimer, console};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../../custom_components/comelit/frontend/miniapp/webcodecs.js"), "utf8"), browser);
  const socket = {readyState: 1, bufferedAmount: 0, congested: false, send(frame) {
    if (typeof frame === "string") { commands.push(JSON.parse(frame)); return; }
    assert.equal(this.bufferedAmount, 0, "Never append to an already buffered WebSocket");
    assert.equal(frame[0], 0xa2);
    assert.equal((frame.byteLength - 5) % 322, 0);
    assert.ok(frame.byteLength <= 5 + 8 * 322);
    const header = new DataView(frame.buffer, frame.byteOffset, frame.byteLength);
    assert.equal(header.getUint32(1), viewer._micBinding);
    for (let pos = 5; pos < frame.byteLength; pos += 322) {
      const remaining = header.getUint16(pos);
      assert.ok(remaining > 0 && remaining <= 180);
      const pcm = new Uint8Array(321);
      pcm[0] = 0xa1;
      pcm.set(frame.subarray(pos + 2, pos + 322), 1);
      frames.push({time: now, bytes: pcm});
    }
    this.bufferedAmount += frame.byteLength;
    setTimeout(() => { if (!this.congested) this.bufferedAmount = 0; }, 1);
  }};
  const track = {enabled: true, readyState: "live", stop() {this.readyState = "ended";}};
  const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
  const node = () => ({connect() {}, disconnect() {}});
  const context = {state: "running", sampleRate, currentTime: 0, destination: {},
    createMediaStreamSource: node, createScriptProcessor: node, close: async () => {}};
  const viewer = Object.assign(Object.create(Viewer.prototype), {wallPanel: true, eventId: "ring-fixture", _audioStream: stream,
    _audioContext: context, _socket: socket, _running: true, isConnected: true, _audioTx: true,
    _hass: {comelitStateFresh: true}, _micBinding: 7, _micState: "ready", _callPhase: "in_call",
    _audioListening: true, _audioRequest: 0, _audioSources: new Set(), _syncControls() {}});
  viewer._stats = viewer._newStats();
  viewer._startMicCapture(context, stream, socket, worklet);
  let playbackTime = 0;
  const callback = (length = 4096, value = 0.1, lagMs = 0, clockJumpMs = 0) => {
    playbackTime += length / context.sampleRate + clockJumpMs / 1000;
    context.currentTime = playbackTime + lagMs / 1000;
    viewer._micProcessor.onaudioprocess({playbackTime, inputBuffer: {getChannelData: () => new Float32Array(length).fill(value)}});
  };
  return {viewer, context, socket, stream, track, commands, frames, document, callback, advance, browser, Viewer,
    now: () => now, setTimeout, clearTimeout: clearTimer, jump: target => {assert.ok(target >= now); now = target;}, stall: target => {
      assert.ok(target >= now); now = target;
      for (const [id, timer] of [...timers]) if (timer.at <= target && timers.delete(id)) timer.fn();
    }};
}

async function verifyPanelWorklet() {
  // Execute the actual render-thread source against a controlled quantum and
  // a port with no ACKs. Only synthetic constant samples, never a microphone.
  let Processor;
  const messages = [];
  const render = {currentFrame: 0, Float32Array, AudioWorkletProcessor: class {
    constructor() { this.port = {postMessage: (data) => messages.push(data)}; }
  }, registerProcessor: (name, value) => { assert.equal(name, "comelit-panel-mic"); Processor = value; }};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,
    "../../custom_components/comelit/frontend/miniapp/panel-mic-worklet.js"), "utf8"), render);
  const processor = new Processor();
  const state = (generation, enabled) => processor.port.onmessage({data: {type: "state", generation, enabled}});
  const ack = (generation, sequence) => processor.port.onmessage({data: {type: "ack", generation, sequence}});
  const quantum = (value = 0.25) => {
    const output = new Float32Array(128).fill(1);
    assert.equal(processor.process([[new Float32Array(128).fill(value)]], [[output]]), true);
    assert.ok(output.every(x => x === 0), "Never play microphone input");
    render.currentFrame += 128;
  };
  for (let n = 0; n < 8; n++) quantum();
  assert.equal(messages.length, 0, "Disabled before explicit ready");
  state(1, true);
  for (let n = 0; n < 40; n++) quantum();
  assert.equal(messages.length, 6, "Credit cap during stalled main thread");
  assert.ok(messages.every(m => m.samples.length === 512 && m.quantum === 128 && m.generation === 1));
  assert.equal(messages[1].boundaryN, 4);
  assert.equal(messages[1].boundarySq, 0);
  assert.equal(processor.outstanding.size, 6);
  ack(0, messages[0].sequence);
  for (let n = 0; n < 4; n++) quantum();
  assert.equal(messages.length, 6, "Stale ACK does not release credit");
  ack(1, messages[0].sequence);
  for (let n = 0; n < 4; n++) quantum(0.5);
  assert.equal(messages.length, 7);
  assert.equal(messages.at(-1).dropped, 5 * 512);
  assert.ok(messages.at(-1).samples.every(x => x === 0.5), "No expired backlog after stall");
  state(2, false);
  for (let n = 0; n < 8; n++) quantum();
  assert.equal(messages.length, 7);
  state(3, true);
  for (let n = 0; n < 4; n++) quantum(0.75);
  assert.equal(messages.length, 7, "Credit cap survives generation change");
  ack(1, messages[1].sequence);
  for (let n = 0; n < 4; n++) quantum(0.75);
  assert.equal(messages.at(-1).generation, 3);
  assert.ok(messages.at(-1).samples.every(x => x === 0.75));

  // Link actual render processor and actual viewer with a delayed
  // MessagePort. Start a 136/152 ms stall with 24 ms already accumulated:
  // five blocks fit and remain within the original freshness deadline.
  for (const stallQuanta of [17, 19, 32]) {
    const bridge = new Processor();
    render.currentFrame = 0;
    messages.length = 0;
    const port = {connect() {}, disconnect() {}, port: {
      postMessage: data => bridge.port.onmessage({data}), close() {}
    }};
    const live = fixture(16000, port);
    live.viewer._micState = "pending";
    live.viewer._micAwaitingReady = true;
    live.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
    const renderQuantum = value => {
      bridge.process([[new Float32Array(128).fill(value)]], []);
      render.currentFrame += 128;
    };
    for (let n = 0; n < 3; n++) renderQuantum(0.1);
    for (let n = 0; n < stallQuanta; n++) renderQuantum(0.1 + Math.floor((n + 3) / 4) * 0.05);
    const total = 3 + stallQuanta;
    live.context.currentTime = render.currentFrame / 16000;
    live.jump(live.now() + total * 8);
    const pending = messages.splice(0);
    assert.equal(pending.length, Math.min(6, Math.floor(total / 4)));
    for (const data of pending) port.port.onmessage({data});
    live.advance(live.now() + 180);
    if (stallQuanta < 32) {
      assert.equal(live.viewer._stats.panelMicLateCallbacks, 0);
      assert.equal(live.viewer._stats.panelMicWorkletDropped, 0);
      assert.equal(live.frames.length, 8, "Five fresh 32ms blocks survive the stall");
    } else {
      assert.ok(live.viewer._stats.panelMicLateCallbacks > 0, "Expired blocks rejected");
      assert.ok(live.frames.length < 8, "Never replay the full aged backlog");
      assert.ok(pending.filter(data => (live.context.currentTime - data.startFrame / 16000) * 1000 >= 180).length > 0);
    }
    assert.equal(bridge.outstanding.size, 0);
    live.viewer._stopMic();
  }

  // The actual viewer must discard queued messages across mute, rebind and
  // teardown; only explicit server ready enables a render generation.
  const posted = [];
  const worklet = {connect() {}, disconnect() {}, port: {
    postMessage: m => posted.push(m), close() {this.closed = true;}
  }};
  const f = fixture(16000, worklet);
  f.viewer._micState = "pending";
  f.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
  assert.equal(posted.length, 0, "Old ready before a claim cannot enable microphone");
  assert.equal(f.viewer._micState, "pending");
  f.viewer._micAwaitingReady = true;
  f.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
  assert.equal(posted[0].enabled, true);
  const generation = posted[0].generation;
  const receive = (gen, value, startFrame = 0) => {
    f.context.currentTime = (startFrame + 512) / 16000;
    worklet.port.onmessage?.({data: {type: "block", generation: gen, sequence: startFrame + 1, startFrame,
      samples: new Float32Array(512).fill(value), quantum: 128, dropped: 0,
      boundaryN: 3, boundarySq: 0, interiorN: 64, interiorSq: 0}});
  };
  receive(generation, 0.25);
  f.advance(f.now() + 40);
  assert.equal(f.frames.length, 1);
  assert.equal(f.viewer._stats.panelMicCaptureMode, "worklet");
  assert.equal(f.viewer._stats.panelMicWorkletQuantum, 128);
  assert.equal(posted.at(-1).type, "ack");
  await f.viewer._toggleMic();
  assert.equal(posted.at(-1).enabled, false);
  receive(generation, 0.1, 512);
  f.advance(f.now() + 40);
  assert.equal(f.frames.length, 1, "Late block after mute");
  await f.viewer._toggleMic();
  receive(generation, 0.1, 1024);
  f.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
  const fresh = posted.at(-1).generation;
  assert.ok(fresh > generation);
  receive(generation, 0.1, 1536);
  receive(fresh, 0.75, 2048);
  f.advance(f.now() + 40);
  assert.equal(f.frames.length, 2);
  assert.ok(new DataView(f.frames.at(-1).bytes.buffer).getInt16(1, true) >= 24000);
  const staleHandler = worklet.port.onmessage;
  f.viewer._audioStatus({mic: "off", tx: true, binding: 8});
  assert.equal(worklet.port.closed, true);
  assert.equal(worklet.port.onmessage, null);
  staleHandler({data: {type: "block", generation: fresh}});
  f.advance(f.now() + 250);
  assert.equal(f.frames.length, 2, "Old worklet cannot send after rebind");
  assert.equal(f.track.readyState, "ended");

  // Delivery older than the 180ms deadline must not reach the socket;
  // the next fresh block recovers without retaining the stale partial.
  const delayedPort = {connect() {}, disconnect() {}, port: {
    postMessage() {}, close() {}
  }};
  const delayed = fixture(16000, delayedPort);
  delayed.viewer._micState = "pending";
  delayed.viewer._micAwaitingReady = true;
  delayed.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
  const block = (startFrame, currentTime, value) => {
    delayed.context.currentTime = currentTime;
    delayedPort.port.onmessage({data: {type: "block", generation: 1, sequence: startFrame + 1,
      startFrame, samples: new Float32Array(512).fill(value), quantum: 128, dropped: 0,
      boundaryN: 0, boundarySq: 0, interiorN: 0, interiorSq: 0}});
  };
  block(0, 0.2, 0.1);
  delayed.advance(delayed.now() + 200);
  assert.equal(delayed.frames.length, 0);
  assert.equal(delayed.viewer._stats.panelMicLateCallbacks, 1);
  block(3200, 0.232, 0.5);
  delayed.advance(delayed.now() + 40);
  assert.equal(delayed.frames.length, 1);
  assert.ok(new DataView(delayed.frames[0].bytes.buffer).getInt16(1, true) >= 16000);
  // A skipped block cannot combine partially filled PCM across the gap.
  block(4224, 0.296, 0.75);
  delayed.advance(delayed.now() + 40);
  assert.equal(delayed.frames.length, 2);
  assert.ok(new DataView(delayed.frames.at(-1).bytes.buffer).getInt16(1, true) >= 24000);
  assert.equal(delayed.viewer._stats.panelMicCaptureResets, 2);

  for (const cancelled of [false, true]) {
    const test = fixture(16000);
    test.viewer._audioStream = null;
    test.viewer._micProcessor = test.viewer._micSource = test.viewer._resetMicFrame = null;
    test.viewer._micState = "off";
    test.track.addEventListener = () => {};
    test.context.resume = async () => {};
    test.browser.AudioContext = class {};
    test.browser.navigator = {mediaDevices: {getUserMedia: async options => {
      assert.equal(JSON.stringify(options), JSON.stringify({audio: {
        echoCancellation: false, noiseSuppression: false, autoGainControl: false
      }}));
      return test.stream;
    }}};
    let resolve, entered;
    const preparing = new Promise(r => {entered = r;});
    const pending = new Promise(r => {resolve = r;});
    const states = [];
    const node = {connect() {}, disconnect() {}, port: {
      postMessage: m => states.push(m), close() {this.closed = true;}
    }};
    test.viewer._preparePanelMicWorklet = () => {entered(); return pending;};
    const gesture = test.viewer._toggleMic();
    await Promise.race([preparing, gesture.then(() => {throw Error("Gesture exited before module preparation");})]);
    test.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
    assert.equal(test.viewer._micState, "pending");
    assert.equal(test.commands.filter(m => m.action === "claim").length, 0);
    if (cancelled) test.viewer._stopMic();
    resolve(node);
    await gesture;
    if (cancelled) {
      assert.equal(node.port.closed, true);
      assert.equal(test.commands.filter(m => m.action === "claim").length, 0);
      assert.equal(test.track.readyState, "ended");
    } else {
      assert.equal(test.commands.filter(m => m.action === "claim").length, 1);
      assert.equal(test.viewer._micState, "pending");
      test.viewer._audioStatus({mic: "ready", tx: true, binding: 7});
      assert.equal(states[0].enabled, true);
      test.viewer._stopMic();
      assert.equal(node.port.closed, true);
    }
  }

  // Module loading is same-origin and falls back without changing CSP.
  const test = fixture();
  const requests = [];
  test.browser.URL = URL;
  test.browser.location = {origin: "https://panel.example"};
  test.document.querySelector = selector => {
    assert.ok(selector.includes('script[src="miniapp/webcodecs.js"]'));
    return {src: "https://panel.example/comelit/1.10.0b19/miniapp/webcodecs.js"};
  };
  test.browser.AudioWorkletNode = class {constructor(context, name, options) {this.name = name; this.options = options;}};
  const context = {audioWorklet: {addModule: async url => requests.push(url)}};
  assert.equal((await test.viewer._preparePanelMicWorklet(context)).name, "comelit-panel-mic");
  assert.deepEqual(requests, ["https://panel.example/comelit/1.10.0b19/miniapp/panel-mic-worklet.js"]);
  const warnings = [];
  test.browser.console = {...console, warn: message => warnings.push(message)};
  context.audioWorklet.addModule = async () => {throw Error("old asset");};
  assert.equal(await test.viewer._preparePanelMicWorklet(context), null);
  assert.equal(await test.viewer._preparePanelMicWorklet({}), null);
  test.document.querySelector = () => null;
  assert.equal(await test.viewer._preparePanelMicWorklet(context), null);
  test.document.querySelector = () => ({src: "https://external.example/miniapp/webcodecs.js"});
  assert.equal(await test.viewer._preparePanelMicWorklet(context), null);
  assert.deepEqual(warnings, [
    "P139_PANEL_MIC_WORKLET_FALLBACK=module_or_node_failed",
    "P139_PANEL_MIC_WORKLET_FALLBACK=unsupported",
    "P139_PANEL_MIC_WORKLET_FALLBACK=script_missing",
    "P139_PANEL_MIC_WORKLET_FALLBACK=origin_mismatch",
  ]);
  console.log("PANEL_MIC_WORKLET=PASS credit=6, explicit ready, stale mute/rebind rejected, fallback");
}

async function verifyPanelAnswerAndPreview() {
  const drain = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
  function answerFixture(wallPanel = true) {
    const f = fixture(wallPanel ? 16000 : 44100);
    f.viewer.wallPanel = wallPanel;
    f.viewer.compactControls = true;
    f.viewer._stopMic("", false);
    Object.assign(f.viewer, {_audioListening: false, _audioListenSocket: null, _callPhase: "ringing",
      _answerAttempted: false, _audioAvailable: true, _audioTx: false, _micBinding: null});
    f.browser.AudioContext = class {constructor() {return f.context;}};
    f.context.resume = async () => {};
    f.context.close = async () => { f.context.state = "closed"; };
    let resolve, reject, prompts = 0;
    const track = {enabled: true, readyState: "live", muted: false, stop() {
      this.readyState = "ended"; this.enabled = false;
    }, addEventListener() {}, getSettings() { return {sampleRate: 16000, channelCount: 1}; }};
    const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
    f.browser.navigator = {mediaDevices: {getUserMedia(options) {
      assert.equal(JSON.stringify(options), JSON.stringify({audio: wallPanel ? {
        echoCancellation: false, noiseSuppression: false, autoGainControl: false
      } : {echoCancellation: true}}));
      prompts++;
      return new Promise((ok, no) => {resolve = ok; reject = no;});
    }}};
    return {...f, track, stream, resolve: () => resolve(stream), reject: () => reject(new Error("denied")),
      prompts: () => prompts, actions: () => f.commands.filter(x => x.type === "audio").map(x => x.action),
      answer: accepted => f.viewer._handleText(JSON.stringify({type: "answer_result", accepted}), f.socket),
      phase: (binding = null) => f.viewer._audioStatus({call_phase: "in_call", tx: binding !== null, binding}),
    };
  }
  for (const wallPanel of [true, false]) {
    const f = answerFixture(wallPanel);
    assert.equal(f.prompts(), 0);
    f.viewer.wallAction("answer");
    assert.equal(f.prompts(), 1);
    f.resolve();
    await drain();
    assert.equal(f.track.enabled, false);
    assert.deepEqual(f.actions(), []);
    f.phase(9);
    await drain();
    assert.deepEqual(f.actions(), []);
    await f.answer(true);
    await drain();
    assert.deepEqual(f.actions(), ["listen", "claim"]);
    assert.equal(f.commands.find(x => x.action === "claim").binding, 9);
    assert.equal(f.track.enabled, false, "still disabled before native ready proof");
    f.viewer._audioStatus({call_phase:"in_call", tx:true, binding:9, mic:"ready"});
    assert.equal(f.track.enabled, true);
    assert.equal(f.viewer._micState, "ready");
    f.viewer._stopAudio();
    assert.equal(f.track.readyState, "ended");
  }
  {
    const f = answerFixture();
    f.viewer.wallAction("answer");
    await f.answer(true);
    f.phase();
    await drain();
    assert.deepEqual(f.actions(), ["listen"]);
    f.resolve(); await drain();
    assert.equal(f.track.enabled, false);
    f.phase(10); await drain();
    assert.deepEqual(f.actions(), ["listen", "claim"]);
    assert.equal(f.commands.find(x => x.action === "claim").binding, 10);
  }
  for (const [label, stop] of [
    ["negative Answer", f => f.answer(false)],
    ["hidden", f => {f.document.hidden = true; f.viewer._stopAudio();}],
    ["terminal", f => f.viewer._setCallPhase("idle")],
    ["timeout", f => f.advance(f.now() + 15001)],
  ]) {
    const f = answerFixture();
    f.viewer.wallAction("answer");
    await stop(f);
    f.resolve(); await drain();
    assert.equal(f.track.readyState, "ended", label);
    assert.deepEqual(f.actions(), [], label);
  }
  {
    const f = answerFixture();
    f.viewer.wallAction("answer");
    await f.answer(true); f.phase(11);
    f.reject(); await drain();
    assert.deepEqual(f.actions(), ["listen"]);
    assert.equal(f.viewer._audioListening, true);
    assert.equal(f.viewer._micMessage, "Микрофон недоступен.");
  }
  {
    const f = answerFixture();
    f.viewer.wallAction("answer");
    await f.answer(true); f.phase();
    await drain();
    f.viewer.wallAction("mic");
    f.resolve(); await drain();
    assert.equal(f.track.readyState, "ended");
    f.phase(12); await drain();
    assert.deepEqual(f.actions(), ["listen"]);
    assert.equal(f.prompts(), 1);
  }
  {
    const f = answerFixture();
    f.phase(13); await drain();
    assert.equal(f.prompts(), 0, "external Answer cannot capture");
    assert.deepEqual(f.actions(), []);
  }
  let Card;
  const document = {hidden:false, hasFocus:()=>true};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,
    "../../custom_components/comelit/frontend/comelit-card.js"), "utf8"), {
    HTMLElement: class {}, document, window:{}, customElements:{get:()=>null,define:(_,c)=>{Card=c;}},
  });
  const call = {state:"idle", eventId:null, mediaAttached:false};
  let ready = true, count = 0;
  const card = Object.assign(Object.create(Card.prototype), {
    isConnected:true, _hass:{comelitStateFresh:true, comelitPreviewEpoch:1},
    _wallPreviewEpochUsed:null, _wallPreviewTabRequested:false,
    _callPresentation:()=>call, _wallIdlePreviewReady:()=>ready,
    _toggleEntrance() {count++; this._maybeOpenWallPreview();},
  });
  card._maybeOpenWallPreview(); card._maybeOpenWallPreview();
  assert.equal(count, 1, "one launch including reentry/poll");
  card._hass.comelitPreviewEpoch=2;
  call.state="ringing"; call.eventId="ring"; card._maybeOpenWallPreview();
  Object.assign(call,{state:"idle",eventId:null}); card._maybeOpenWallPreview();
  assert.equal(count, 1, "Ring terminal must not reopen an idle preview");
  card._hass.comelitPreviewEpoch=3; document.hidden=true; card._maybeOpenWallPreview();
  assert.equal(count, 1);
  document.hidden=false; ready=false; card._maybeOpenWallPreview();
  assert.equal(count, 1);
  ready=true; card._maybeOpenWallPreview(); assert.equal(count, 2);
  card._wallPreviewTabRequested=true; card._maybeOpenWallPreview(); assert.equal(count, 3);
  {
    let finishRead, mounted = 0, focused = true;
    document.hasFocus = () => focused;
    const call = {state:"idle",eventId:null,mediaAttached:false};
    const c = Object.assign(Object.create(Card.prototype), {
      isConnected:true, _wallLayout:true, _hass:{comelitStateFresh:true,
        refreshComelitState:()=>new Promise(resolve=>{finishRead=resolve;})},
      _entranceResumeGeneration:0, _intercomViewerGeneration:0,
      _intercomModel:()=>({}), _canOpenEntrance:()=>true,
      _cameraPresentation:()=>({channelState:"idle", entityId:"camera.fixture"}),
      _callPresentation:()=>call, _updateDynamicState(){}, _mountIntercomViewer(){mounted++;},
    });
    const pending = c._toggleEntrance();
    focused = false; finishRead({}); await pending;
    assert.equal(mounted, 0, "blur during the authorization refresh cannot mount a preview");
    document.hasFocus = () => true;
  }
  // Telegram's scoped native foreground replaces unreliable Android DOM
  // focus only for its own compact host. All post-await admission still
  // rejects hidden, deactivated, stale and superseded Call state.
  for (const scenario of ["active","deactivated","hidden","stale","ring"]) {
    let finishRead, mounted=0, active=true;
    document.hasFocus=()=>false;
    const call={state:"idle",eventId:null,mediaAttached:false};
    const c=Object.assign(Object.create(Card.prototype),{
      isConnected:true,_wallLayout:true,_hass:{comelitStateFresh:true,
        comelitHostForeground:()=>active,comelitHostActive:()=>active,
        refreshComelitState:()=>new Promise(resolve=>{finishRead=resolve;})},
      _entranceResumeGeneration:0,_intercomViewerGeneration:0,
      _intercomModel:()=>({}),_canOpenEntrance:()=>true,
      _cameraPresentation:()=>({channelState:"idle",entityId:"camera.fixture"}),
      _callPresentation:()=>({...call}),_updateDynamicState(){},_mountIntercomViewer(){mounted++;},
    });
    const pending=c._toggleEntrance();
    if(scenario==="deactivated") active=false;
    if(scenario==="hidden") document.hidden=true;
    if(scenario==="stale") c._hass.comelitStateFresh=false;
    if(scenario==="ring") Object.assign(call,{state:"ringing",eventId:"ring",mediaAttached:true});
    finishRead({});await pending;
    assert.equal(mounted,scenario==="active"?1:0,scenario);
    document.hidden=false;
  }
  {
    let moduleReady,active=true,closed=0;
    const target={textContent:""},intent={eventId:null};
    const c=Object.assign(Object.create(Card.prototype),{
      _wallLayout:true,_hass:{comelitStateFresh:true,comelitHostForeground:()=>active,comelitHostActive:()=>active},
      _entranceIntent:intent,_entranceIntentMatches:()=>true,shadowRoot:{querySelector:()=>target},
      _loadEntranceWebCodecs:()=>new Promise(resolve=>{moduleReady=resolve;}),
      endEntranceViewing(){closed++;},_updateDynamicState(){},
    });
    const pending=c._mountIntercomViewer();
    active=false;moduleReady();await pending;
    assert.equal(closed,1,"deactivation during module loading must prevent mount");
  }
  document.hasFocus=()=>true;
  console.log("TELEGRAM_FOREGROUND=PASS native active no DOM focus, deactivation/hidden/stale/ring/read/module guards; Panel focus preserved");
  console.log("PANEL_ANSWER_PREVIEW=PASS epoch, gesture, ACK/phase/binding, disabled track, cancellation, denial");
}

async function verifyIndependentVideoLifetime() {
  for (const wallPanel of [true, false]) {
    const f = fixture();
    Object.assign(f.viewer, {
      wallPanel, compactControls:true, _embedded:true,
      _hass:{comelitMiniApp:true,comelitStateFresh:true},
      _selectedCamera:()=>({kind:"intercom_entrance"}),
      _videoGeneration:0,_videoIndependentAdmitted:true,
      _videoFailed:false,_videoConfig:null,_videoRetryGeneration:0,_videoRetryPending:false,_audioAvailable:true,
      _activityTimer:null,_timer:null,_pendingBinary:[],_pendingReceives:[],_pendingDecodeStarts:[],_emitFinal(){},_notifyEmbeddedTerminal(){},
    });
    f.viewer._stats.intercomMediaReadyAt=100;
    const processor=f.viewer._micProcessor;
    f.viewer._armVideoTimeout(f.socket);
    f.advance(f.now()+15001);
    assert.equal(f.viewer.wallControlState().videoRetry,true);
    assert.equal(f.viewer.liveSocket,f.socket);
    assert.equal(f.viewer._micProcessor,processor);
    assert.equal(f.track.readyState,"live");
    assert.deepEqual(f.commands.filter(x=>x.type.startsWith("video")), [{type:"video_pause"}]);
    await f.viewer.retryVideo();
    assert.equal(f.viewer.wallControlState().videoRetry,false);
    assert.deepEqual(f.commands.filter(x=>x.type.startsWith("video")), [{type:"video_pause"},{type:"video_retry",generation:1}]);
    f.viewer._handleBinary(new ArrayBuffer(1));
    assert.equal(f.viewer.liveSocket,null,"malformed protocol must still stop the entire session");
    assert.equal(f.track.readyState,"ended");
  }
  const f = fixture();
  const drawn = [], decoded = [], discarded = [];
  Object.assign(f.viewer, {
    wallPanel:true,compactControls:true,_embedded:true,
    _hass:{comelitMiniApp:true,comelitPanel:true,comelitStateFresh:true},
    _selectedCamera:()=>({kind:"intercom_entrance"}),
    _videoGeneration:0,_videoIndependentAdmitted:true,_helloReceived:true,
    _videoFailed:true,_videoConfig:{codec:"avc1.42E01E"},_videoRetryGeneration:0,
    _videoRetryPending:false,_audioAvailable:true,_activityTimer:null,_timer:null,
    _decoder:null,_pendingBinary:[],_pendingReceives:[],_pendingDecodeStarts:[],
    _drawFrame:frame=>drawn.push(frame.timestamp),_emitFinal(){},_notifyEmbeddedTerminal(){},
    _refreshCounters(){},
  });
  f.viewer._stats.intercomMediaReadyAt=100;
  f.viewer._stats.attachedWebCodecs=true;
  // Synthetic decoder models WebView107 rejecting a recovery-point AU as
  // its first chunk until a compatible IDR has initialized the decoder.
  Object.assign(f.browser,{
    ArrayBuffer,Uint8Array,DataView,
    atob:value=>Buffer.from(value,"base64").toString("binary"),
    EncodedVideoChunk:class {constructor(init){Object.assign(this,init);}},
    VideoDecoder:class {
      static async isConfigSupported(){return {supported:true};}
      constructor(callbacks){this.callbacks=callbacks;this.state="configured";this.decodeQueueSize=0;this.seeded=false;}
      configure(){}
      decode(chunk){
        const nal=new Uint8Array(chunk.data)[4]&31;
        if (nal===5) this.seeded=true;
        if (!this.seeded) throw Error("legacy decoder requires IDR");
        decoded.push([chunk.timestamp,nal]);
        this.callbacks.output({timestamp:chunk.timestamp,close(){discarded.push(chunk.timestamp);}});
      }
      close(){this.state="closed";}
    },
  });
  const frame = new ArrayBuffer(42);
  const data = new DataView(frame);
  data.setUint8(0,2);data.setUint8(1,1|4);data.setUint32(4,1);data.setUint32(12,33333);data.setUint32(32,6);
  new Uint8Array(frame,36).set([0,0,0,1,0x06,0x88]);
  await f.viewer.retryVideo();
  f.viewer._handleBinary(frame);
  await f.viewer._handleText(JSON.stringify({type:"video_retry_ready",generation:0}),f.socket);
  await f.viewer._handleText(JSON.stringify({type:"video_unavailable",generation:0,code:"source_unavailable"}),f.socket);
  assert.equal(f.viewer._decoder,null);
  assert.equal(f.viewer._pendingBinary.length,0);
  const decoder_seed=Buffer.from([0,0,0,1,0x65,0x88]).toString("base64");
  await f.viewer._handleText(JSON.stringify({type:"video_retry_ready",generation:1,decoder_seed}),f.socket);
  f.viewer._handleBinary(frame);
  assert.deepEqual(decoded,[[-1,5],[33333,6]]);
  assert.deepEqual(discarded,[-1],"historical IDR must never be displayed");
  assert.deepEqual(drawn,[33333]);
  assert.equal(f.viewer.liveSocket,f.socket);
  assert.equal(f.track.readyState,"live");
  console.log("INDEPENDENT_VIDEO_LIFETIME=PASS timeout, retry, same microphone, stale data rejected, legacy decoder seed, malformed protocol terminal");
}

async function verifyPanelMicPacing() {
  await verifyIndependentVideoLifetime();
  await verifyPanelWorklet();
  await verifyPanelAnswerAndPreview();
  // 10 normal 93 ms blocks, noninteger resampling; the original callback
  // drops all but one frame per block and resets the partial frame each time.
  const f = fixture();
  for (let i = 0; i < 10; i++) {
    f.advance(100 + i * 4096 / 44100 * 1000);
    f.callback(4096, (i + 1) / 20);
  }
  f.advance(f.now() + 140);
  const expected = Math.floor(10 * 4096 * 8000 / 44100 / 160);
  assert.equal(f.frames.length, expected, "All complete frames survive the long callback cadence");
  assert.equal(f.viewer._stats.panelMicFramesMade, expected);
  assert.equal(f.viewer._stats.panelMicDropped, 0);
  assert.ok(f.viewer._stats.panelMicQueueMax <= 8);
  assert.ok(f.frames.every(frame => frame.bytes.length === 321 && frame.bytes[0] === 0xa1), "Correct 20ms PCM frames");
  const values = f.frames.map(frame => new DataView(frame.bytes.buffer).getInt16(1, true));
  assert.ok(values.every((v, i) => i === 0 || v >= values[i - 1]), "FIFO order and independent packet copies");
  assert.ok(new Set(values).size >= 10, "Samples are not overwritten or duplicated");
  assert.equal(f.viewer._stats.audioMicWsFrames, expected);
  assert.equal(f.viewer._stats.panelMicBlockMax, 4096);
  assert.equal(f.viewer._stats.panelMicSampleRate, 44100);
  const stats = f.viewer._stats;
  assert.ok(stats.panelMicLevelN > 0 && stats.panelMicPcmN > 0);
  assert.ok(Math.abs(stats.panelMicPeak - 0.5) < 0.001);
  assert.ok(Math.abs(stats.panelMicPcmPeak - 0.5) < 0.001);
  assert.ok(Math.abs(Math.sqrt(stats.panelMicLevelSq / stats.panelMicLevelN) - Math.sqrt(stats.panelMicPcmSq / stats.panelMicPcmN)) < 0.01);
  assert.equal(stats.panelMicClipped, 0);
  assert.equal(stats.panelMicSettings, "-1,-1,-1,0,0");
  assert.equal(stats.panelMicRawBoundaryN, 9);
  assert.ok(stats.panelMicRawBoundarySq > 0);
  assert.equal(stats.panelMicRawInteriorSq, 0, "Constant blocks differ only at callback boundary");
  assert.equal(stats.panelMicPcmBoundaryN, 9);

  // PanelPRO asks for the rate matching its observed 16 kHz microphone
  // track; legacy implementations may reject/ignore constructor options.
  for (const [wallPanel, mode, rate, requests, diagnostic] of [
    [true, "supported", 16000, [16000], "16000,16000,0"],
    [true, "rejected", 44100, [16000, null], "16000,44100,1"],
    [true, "ignored", 44100, [16000], "16000,44100,0"],
    [false, "supported", 44100, [null], "0,0,0"],
  ]) {
    const test = fixture();
    const calls = [];
    test.browser.AudioContext = class {
      constructor(options) {
        calls.push(options?.sampleRate ?? null);
        if (mode === "rejected" && options) throw new Error("unsupported sampleRate");
        this.sampleRate = mode === "ignored" ? 44100 : options?.sampleRate || 44100;
      }
    };
    const viewer = Object.assign(Object.create(test.Viewer.prototype), {wallPanel, _audioContext: null});
    viewer._stats = viewer._newStats();
    const context = viewer._audioContextForGesture();
    assert.equal(context.sampleRate, rate);
    assert.equal(viewer._audioContextForGesture(), context, "Mic and playback share a single context");
    assert.deepEqual(calls, requests);
    assert.equal(viewer._stats.panelAudioContext, diagnostic);
  }
  // 512 sample callbacks at 16 kHz produce 32 ms blocks. The 8 kHz wire
  // frames cross block boundaries without dropping partial samples.
  const matched = fixture(16000);
  for (let i = 0; i < 50; i++) {
    matched.advance(100 + i * 32);
    matched.callback(512, 0.25);
  }
  matched.advance(matched.now() + 180);
  assert.equal(matched.frames.length, 80);
  assert.equal(matched.viewer._stats.panelMicFramesMade, 80);
  assert.equal(matched.viewer._stats.panelMicDropped, 0);
  assert.equal(matched.viewer._stats.panelMicSampleRate, 16000);
  assert.equal(matched.viewer._stats.panelMicRawBoundaryN, 49);
  assert.equal(matched.viewer._stats.panelMicRawBoundarySq, 0);
  assert.ok(matched.frames.every(frame => new DataView(frame.bytes.buffer).getInt16(1, true) === 8191));

  // Burst of small contiguous blocks reflecting delayed event-loop delivery.
  const batched = fixture();
  for (let i = 0; i < 8; i++) batched.callback(512, 0.2, 60 - i * 8);
  batched.advance(batched.now() + 120);
  assert.equal(batched.frames.length, 4);
  assert.equal(batched.viewer._stats.panelMicLateCallbacks, 0);
  // Real PanelPRO yields 512-sample callbacks and gaps up to 131ms. Deliver
  // ten contiguous blocks per burst plus jitter in the reported audio clock.
  const legacy = fixture();
  for (let i = 0; i < 10; i++) {
    legacy.advance(100 + i * 5120 / 44100 * 1000);
    for (let j = 0; j < 10; j++) legacy.callback(512, 0.25, 0, j === 0 && i > 0 ? 90 : 0);
  }
  legacy.advance(legacy.now() + 180);
  const legacyExpected = Math.floor(100 * 512 * 8000 / 44100 / 160);
  assert.equal(legacy.frames.length, legacyExpected);
  assert.equal(legacy.viewer._stats.panelMicFramesMade, legacyExpected);
  assert.equal(legacy.viewer._stats.panelMicCleared, 0);
  assert.equal(legacy.viewer._stats.panelMicCaptureResets, 0);
  // Even a true long clock discontinuity must not discard already formed,
  // fresh frames. Only the incomplete resampler accumulator is cleared.
  const gap = fixture();
  gap.callback(4096, 0.1);
  gap.advance(gap.now());
  gap.callback(512, 0.8, 0, 300);
  gap.advance(gap.now() + 179);
  assert.equal(gap.frames.length, 4);
  assert.ok(gap.frames.every(frame => new DataView(frame.bytes.buffer).getInt16(1, true) < 4000));
  assert.equal(gap.viewer._stats.panelMicCaptureResets, 1);
  assert.equal(gap.viewer._stats.panelMicCleared, 0);
  assert.ok(gap.viewer._stats.panelMicPartialDiscarded > 0);
  // Multiple 133ms main-thread stalls must not reduce the long-term rate.
  const overdue = fixture();
  for (let i = 0; i < 10; i++) {
    if (i) { overdue.jump(overdue.now() + 133); overdue.socket.bufferedAmount = 0; }
    for (let j = 0; j < 11; j++) overdue.callback(512, 0.3);
    overdue.advance(overdue.now() + 1);
  }
  overdue.advance(overdue.now() + 120);
  assert.equal(overdue.frames.length, Math.floor(110 * 512 * 8000 / 44100 / 160));
  assert.equal(overdue.viewer._stats.panelMicDropped, 0);
  // No resend of expired queued content on congestion recovery.
  const congested = fixture();
  congested.socket.bufferedAmount = 321;
  congested.socket.congested = true;
  congested.callback();
  congested.advance(congested.now() + 180);
  assert.equal(congested.frames.length, 0);
  assert.equal(congested.viewer._stats.panelMicDropped, 4);
  congested.socket.bufferedAmount = 0;
  congested.socket.congested = false;
  congested.advance(congested.now() + 80);
  assert.equal(congested.frames.length, 0);
  congested.callback();
  congested.advance(congested.now() + 130);
  assert.equal(congested.frames.length, 4);
  // A much larger delayed input block never fills an unbounded queue.
  const capped = fixture();
  capped.callback(16384);
  capped.advance(capped.now() + 200);
  assert.equal(capped.frames.length, 8);
  assert.equal(capped.viewer._stats.panelMicQueueMax, 8);
  assert.ok(capped.viewer._stats.panelMicDropped > 0);
  const late = fixture();
  late.callback(4096, 0.4, 190);
  late.advance(late.now() + 200);
  assert.equal(late.frames.length, 0);
  assert.equal(late.viewer._stats.panelMicLateCallbacks, 1);
  // Real mute/unmute path clears both queued and partial PCM. Unmute starts
  // from fresh capture only after the backend ready message.
  const muted = fixture();
  muted.callback(4096, 0.1);
  await muted.viewer._toggleMic();
  muted.advance(muted.now() + 200);
  assert.equal(muted.frames.length, 0);
  assert.equal(muted.track.enabled, false);
  await muted.viewer._toggleMic();
  muted.callback(4096, 0.2);
  muted.advance(muted.now() + 200);
  assert.equal(muted.frames.length, 0);
  muted.viewer._audioStatus({type: "audio", mic: "ready", tx: true, binding: 7});
  muted.callback(4096, 0.5);
  muted.advance(muted.now() + 130);
  assert.equal(muted.frames.length, 4);
  assert.ok(muted.frames.every(frame => new DataView(frame.bytes.buffer).getInt16(1, true) >= 16000));

  for (const [label, invalidate] of [
    ["rebind", f => f.viewer._audioStatus({mic: "off", tx: true, binding: 8})],
    ["mic release", f => f.viewer._stopMic()],
    ["hidden", f => { f.document.hidden = true; }],
    ["stale host", f => { f.viewer._hass.comelitStateFresh = false; }],
    ["socket closed", f => { f.socket.readyState = 3; }],
    ["terminal phase", f => { f.viewer._callPhase = "ending"; }],
  ]) {
    const test = fixture();
    test.callback();
    invalidate(test);
    test.advance(test.now() + 200);
    assert.equal(test.frames.length, 0, label + " must discard queued audio");
  }
  // Preview may use the same paced capture only when it has no Ring ID.
  const preview = fixture();
  preview.viewer.eventId = null;
  preview.viewer._callPhase = null;
  preview.callback();
  preview.advance(preview.now() + 130);
  assert.equal(preview.frames.length, 4);
  preview.callback();
  preview.viewer._setCallPhase("ringing");
  preview.advance(preview.now() + 200);
  assert.equal(preview.frames.length, 4, "Ring revokes old preview PCM");
  assert.equal(preview.track.readyState, "ended");
  console.log(`PANEL_MIC_PACING=PASS frames=${expected} callbacks=10 queue_limit=8 legacy_frames=${legacyExpected}`);
  verifyPanelRxPacing();
}

// Use a virtual audio clock; sources expose their scheduled times and stop
// behavior, not audio output. A 100 ms event-loop burst delivers five frames.
function rxFixture(preview = false, sampleRate = 44100) {
  const f = fixture(sampleRate);
  if (preview) { f.viewer.eventId = null; f.viewer._callPhase = null; }
  f.viewer._audioListenSocket = f.socket;
  f.viewer._audioAvailable = true;
  const scheduled = [];
  Object.defineProperty(f.context, "currentTime", {get: () => f.now() / 1000});
  f.context.createBuffer = (channelCount, length, sampleRate) => {
    assert.equal(channelCount, 1);
    assert.equal(sampleRate, 8000, "RX buffers keep the wire sample rate");
    const samples = new Float32Array(length);
    return {duration: length / sampleRate, getChannelData: () => samples};
  };
  f.context.createBufferSource = () => ({connect() {}, disconnect() {},
    start(at) {
      this.row = {at, value: this.buffer.getChannelData(0)[0], stopped: false, ended: false};
      scheduled.push(this.row);
      this.timer = f.setTimeout(() => {this.row.ended = true; this.onended?.();},
        (at + this.buffer.duration - f.context.currentTime) * 1000);
    }, stop() { this.row.stopped = true; f.clearTimeout(this.timer); }});
  const receive = (value = 1) => {
    const data = new Uint8Array(321);
    data[0] = 0xa1;
    const pcm = new DataView(data.buffer);
    for (let i = 0; i < 160; i++) pcm.setInt16(1 + i * 2, value, true);
    f.viewer._playAudio(data.buffer);
  };
  return {...f, scheduled, receive};
}

function verifyPanelRxPacing() {
  for (const [preview, sampleRate] of [[true, 44100], [false, 44100], [true, 16000], [false, 16000]]) {
    const f = rxFixture(preview, sampleRate);
    for (let i = 0; i < 10; i++) {
      f.advance(100 + i * 100 + (i % 2 ? 50 : 0));
      for (let j = 0; j < 5; j++) f.receive(i * 5 + j + 1);
    }
    f.advance(f.now() + 300);
    assert.equal(f.scheduled.length, 50, "Every useful frame in bounded 100ms bursts plays");
    assert.equal(f.viewer._stats.audioPlaybackCompleted, 50);
    assert.equal(f.viewer._stats.panelRxDropped, 0);
    assert.equal(f.viewer._stats.panelRxUnderruns, 0);
    assert.equal(f.viewer._stats.panelRxMaxGapMs, 150);
    assert.equal(f.viewer._stats.panelRxLongGaps, 5);
    assert.ok(f.scheduled.every((row, i, all) => row.ended && !row.stopped &&
      Math.round(row.value * 32768) === i + 1 && (i === 0 || Math.abs(row.at - all[i-1].at - 0.02) < 1e-6)),
      "20ms continuous audio-clock sequence, FIFO content and no overlapping source");
  }
  const over = rxFixture();
  for (let i = 0; i < 50; i++) over.receive(i + 1);
  assert.equal(over.viewer._stats.panelRxQueueMax, 8);
  assert.ok(over.viewer._stats.panelRxDropped > 0);
  const scheduled = over.scheduled.length;
  over.stall(over.now() + 300);
  assert.equal(over.scheduled.length, scheduled, "Never play expired backlog after a stall");
  assert.equal(over.viewer._panelRxState.queue.length, 0);
  over.receive(111);
  assert.equal(Math.round(over.scheduled.at(-1).value * 32768), 111);
  for (const [label, stop] of [
    ["speaker mute", f => f.viewer._stopPlayback()],
    ["preview→Ring", f => f.viewer._setCallPhase("ringing")],
    ["hidden", f => {f.document.hidden = true; f.viewer._stopAudio();}],
    ["stale host", f => {f.viewer._hass.comelitStateFresh = false; f.viewer._drainPanelAudio(f.viewer._panelRxState);}],
    ["socket closed", f => {f.socket.readyState = 3; f.viewer._drainPanelAudio(f.viewer._panelRxState);}],
  ]) {
    const f = rxFixture(true);
    for (let i = 0; i < 8; i++) f.receive(i + 1);
    const count = f.scheduled.length;
    const old = f.viewer._panelRxState;
    stop(f);
    f.viewer._drainPanelAudio(old);
    f.advance(f.now() + 400);
    assert.equal(f.scheduled.length, count, label + " must discard queued audio");
    assert.ok(f.scheduled.every(row => row.stopped && !row.ended), label + " must stop scheduled audio");
    assert.equal(f.viewer._panelRxState, null);
  }
  console.log("PANEL_RX_PACING=PASS frames=50/50 in preview and attached, queue_limit=8");
}

module.exports = verifyPanelMicPacing;
if (require.main === module) verifyPanelMicPacing().catch(error => { console.error(error); process.exitCode = 1; });
