"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

// Exercise the exact production viewer with a deterministic clock and a
// WebSocket that buffers synchronously, as Chromium does. No media device,
// network, physical call, or actual audio playback is needed.
function fixture() {
  let now = 100, next = 0, Viewer;
  const timers = new Map(), frames = [], commands = [];
  const document = {hidden: false};
  const setTimeout = (fn, delay) => {
    const id = ++next;
    timers.set(id, {at: now + Math.max(0, delay), fn});
    return id;
  };
  const advance = target => {
    assert.ok(target >= now);
    for (let count = 0; count < 10000; count++) {
      const due = [...timers].filter(([, t]) => t.at <= target).sort((a,b) => a[1].at-b[1].at)[0];
      if (!due) { now = target; return; }
      timers.delete(due[0]);
      now = due[1].at;
      due[1].fn();
    }
    throw new Error("Unbounded audio scheduling");
  };
  const browser = {document, HTMLElement: class {}, customElements: {get: () => undefined, define: (_, value) => {Viewer = value;}},
    WebSocket: {OPEN: 1}, performance: {now: () => now}, setTimeout,
    clearTimeout: id => timers.delete(id), console};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname, "../../custom_components/comelit/frontend/miniapp/webcodecs.js"), "utf8"), browser);
  const socket = {readyState: 1, bufferedAmount: 0, congested: false, send(frame) {
    if (typeof frame === "string") { commands.push(JSON.parse(frame)); return; }
    assert.equal(this.bufferedAmount, 0, "Never append to an already buffered WebSocket");
    frames.push({time: now, bytes: Uint8Array.from(frame)});
    this.bufferedAmount += frame.byteLength;
    setTimeout(() => { if (!this.congested) this.bufferedAmount = 0; }, 1);
  }};
  const track = {enabled: true, readyState: "live", stop() {this.readyState = "ended";}};
  const stream = {getTracks: () => [track], getAudioTracks: () => [track]};
  const node = () => ({connect() {}, disconnect() {}});
  const context = {state: "running", sampleRate: 44100, currentTime: 0, destination: {},
    createMediaStreamSource: node, createScriptProcessor: node, close: async () => {}};
  const viewer = Object.assign(Object.create(Viewer.prototype), {wallPanel: true, _audioStream: stream,
    _audioContext: context, _socket: socket, _running: true, isConnected: true, _audioTx: true,
    _hass: {comelitStateFresh: true}, _micBinding: 7, _micState: "ready", _callPhase: "in_call",
    _audioListening: true, _audioRequest: 0, _syncControls() {}});
  viewer._stats = viewer._newStats();
  viewer._startMicCapture(context, stream, socket);
  let playbackTime = 0;
  const callback = (length = 4096, value = 0.1, lagMs = 0) => {
    playbackTime += length / context.sampleRate;
    context.currentTime = playbackTime + lagMs / 1000;
    viewer._micProcessor.onaudioprocess({playbackTime, inputBuffer: {getChannelData: () => new Float32Array(length).fill(value)}});
  };
  return {viewer, context, socket, stream, track, commands, frames, document, callback, advance, now: () => now};
}

async function verifyPanelMicPacing() {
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
  assert.ok(f.viewer._stats.panelMicQueueMax <= 6);
  assert.ok(f.frames.every((frame, i) => frame.bytes.length === 321 && frame.bytes[0] === 0xa1 &&
    (i === 0 || frame.time - f.frames[i - 1].time >= 14.99)), "No catch-up burst, correct 20 ms PCM frames");
  const values = f.frames.map(frame => new DataView(frame.bytes.buffer).getInt16(1, true));
  assert.ok(values.every((v, i) => i === 0 || v >= values[i - 1]), "FIFO order and independent packet copies");
  assert.ok(new Set(values).size >= 10, "Samples are not overwritten or duplicated");
  assert.equal(f.viewer._stats.audioMicWsFrames, expected);
  assert.equal(f.viewer._stats.panelMicBlockMax, 4096);
  assert.equal(f.viewer._stats.panelMicSampleRate, 44100);

  // Burst of small contiguous blocks reflecting delayed event-loop delivery.
  const batched = fixture();
  for (let i = 0; i < 8; i++) batched.callback(512, 0.2, 60 - i * 8);
  batched.advance(batched.now() + 120);
  assert.equal(batched.frames.length, 4);
  assert.equal(batched.viewer._stats.panelMicLateCallbacks, 0);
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
  assert.equal(capped.frames.length, 6);
  assert.equal(capped.viewer._stats.panelMicQueueMax, 6);
  assert.ok(capped.viewer._stats.panelMicDropped > 0);
  const late = fixture();
  late.callback(4096, 0.4, 150);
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
  console.log(`PANEL_MIC_PACING=PASS frames=${expected} callbacks=10 queue_limit=6`);
}

module.exports = verifyPanelMicPacing;
if (require.main === module) verifyPanelMicPacing().catch(error => { console.error(error); process.exitCode = 1; });
